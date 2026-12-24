#!/bin/sh
# 拾光资讯 v11 定时刷新（只有可选的每日简报用模型 key，没有则降级）：
#   t.me 附加信息 → TG/RSS/官方源入库 → 热搜 + 按日归档 → 博主（博客、公众号、即刻、YouTube；微博未配置时只记录状态；X 只读 var/rebang/x-dump 里已有的转储）
#   → 翻译缓存回填（入库时自动查 var/rebang/translate/cache.json）→ 建站 site-v11/
# 幂等、加锁，可每 30 分钟跑一次。任何一步失败：保留上一份数据继续往下走；建站失败则不替换 site-v11。发布由 Mini 负责。
# 用法：sh tools/rebang_refresh.sh --no-publish [--no-fetch]
#   环境：BOX_PYTHON（默认 python3）、REBANG_PUBLIC_BASE（默认 https://news.kwinweng.com/，站点由 nginx 从 rebang/ 子目录挂在根路径）
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
cd "$root"
PY=${BOX_PYTHON:-python3}
BASE=${REBANG_PUBLIC_BASE:-https://news.kwinweng.com/}
REFRESH_TOTAL_TIMEOUT=${REBANG_REFRESH_TOTAL_TIMEOUT:-1800}
STEP_TIMEOUT_TGMETA=${REBANG_STEP_TIMEOUT_TGMETA:-480}
STEP_TIMEOUT_HOTSEARCH=${REBANG_STEP_TIMEOUT_HOTSEARCH:-120}
STEP_TIMEOUT_BLOGGERS=${REBANG_STEP_TIMEOUT_BLOGGERS:-900}
STEP_TIMEOUT_INGEST=${REBANG_STEP_TIMEOUT_INGEST:-300}
STEP_TIMEOUT_BRIEF=${REBANG_STEP_TIMEOUT_BRIEF:-300}
STEP_TIMEOUT_BUILD=${REBANG_STEP_TIMEOUT_BUILD:-300}
KILL_GRACE=${REBANG_KILL_GRACE_SECONDS:-5}
publish=1
fetch=1
for option in "$@"; do
    case "$option" in
        --no-publish) publish=0 ;;
        --no-fetch) fetch=0 ;;
        *) echo "unknown option: $option" >&2; exit 2 ;;
    esac
done
if [ "$publish" = 1 ]; then
    echo 'refresh refused: use the verified Mini publisher, or pass --no-publish for local refresh' >&2
    exit 2
fi
export TZ=Asia/Shanghai
mkdir -p var/rebang/in var/rebang/cache var/rebang/logs
exec 9>>var/rebang/.refresh.lock
if ! flock -n 9; then
    echo "rebang refresh busy; skipped"
    exit 0
fi
resolve_timeout_python() {
    for cand in "${REBANG_TIMEOUT_PYTHON:-}" "$PY" python3 /usr/bin/python3; do
        [ -n "$cand" ] || continue
        out=$("$cand" -c 'import os, signal, subprocess, sys; sys.stdout.write("OK3" if sys.version_info >= (3, 7) else "")' 2>/dev/null || true)
        if [ "$out" = "OK3" ]; then
            printf '%s' "$cand"
            return 0
        fi
    done
    return 1
}
TIMEOUT_PY=$(resolve_timeout_python) || {
    echo 'rebang refresh requires Python 3.7+ for step timeout supervision' >&2
    exit 2
}
REFRESH_DEADLINE=$("$TIMEOUT_PY" -c '
import math, sys, time
total = None
for pair in sys.argv[1:]:
    name, raw = pair.split("=", 1)
    try:
        val = float(raw)
    except ValueError:
        sys.exit(f"invalid timeout {name}={raw!r}: must be a number")
    allow_zero = name == "REBANG_KILL_GRACE_SECONDS"
    if not math.isfinite(val) or (val < 0 if allow_zero else val <= 0):
        op = ">= 0" if allow_zero else "> 0"
        sys.exit(f"invalid timeout {name}={raw!r}: must be {op}")
    if name == "REBANG_REFRESH_TOTAL_TIMEOUT":
        total = val
now = time.clock_gettime(time.CLOCK_MONOTONIC) if hasattr(time, "clock_gettime") else time.time()
sys.stdout.write(f"{now + total:.6f}")
' \
    "REBANG_REFRESH_TOTAL_TIMEOUT=$REFRESH_TOTAL_TIMEOUT" \
    "REBANG_STEP_TIMEOUT_TGMETA=$STEP_TIMEOUT_TGMETA" \
    "REBANG_STEP_TIMEOUT_HOTSEARCH=$STEP_TIMEOUT_HOTSEARCH" \
    "REBANG_STEP_TIMEOUT_BLOGGERS=$STEP_TIMEOUT_BLOGGERS" \
    "REBANG_STEP_TIMEOUT_INGEST=$STEP_TIMEOUT_INGEST" \
    "REBANG_STEP_TIMEOUT_BRIEF=$STEP_TIMEOUT_BRIEF" \
    "REBANG_STEP_TIMEOUT_BUILD=$STEP_TIMEOUT_BUILD" \
    "REBANG_KILL_GRACE_SECONDS=$KILL_GRACE")
log=var/rebang/logs/refresh-$(date +%Y%m%dT%H%M%S).log
status=var/rebang/logs/last-refresh.json
failed=''
run_with_timeout() {  # run_with_timeout <步骤名> <步超时秒> <命令…>：跨平台硬超时并回收整个子进程组
    r_name=$1; r_timeout=$2; shift 2
    "$TIMEOUT_PY" -c '
import os, signal, subprocess, sys, time

def now_mono():
    return time.clock_gettime(time.CLOCK_MONOTONIC) if hasattr(time, "clock_gettime") else time.time()

def kill_group(proc, wait_grace):
    pgid = proc.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    end = time.monotonic() + max(0.0, wait_grace)
    if proc.poll() is None:
        try:
            proc.wait(timeout=max(0.0, end - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
    while time.monotonic() < end:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            break
        time.sleep(min(0.05, max(0.0, end - time.monotonic())))
    still_alive = proc.poll() is None
    if not still_alive:
        try:
            os.killpg(pgid, 0)
            still_alive = True
        except (ProcessLookupError, PermissionError):
            still_alive = False
    if still_alive:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        if proc.poll() is None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        return True
    return False

def main():
    step_name = sys.argv[1]
    step_timeout = float(sys.argv[2])
    deadline = float(sys.argv[3])
    grace = float(sys.argv[4])
    cmd = sys.argv[5:]
    remaining = deadline - now_mono()
    if remaining <= 0:
        sys.stderr.write(f"TIMEOUT {step_name}: total refresh budget exhausted before start\n")
        sys.exit(124)
    effective = min(step_timeout, remaining)
    state = {"proc": None}

    def forward_signal(signum, _frame):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        if state["proc"] is not None:
            kill_group(state["proc"], min(grace, 1.5))
        sys.exit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, forward_signal)

    try:
        proc = subprocess.Popen(cmd, start_new_session=True)
        state["proc"] = proc
    except FileNotFoundError as exc:
        sys.stderr.write(f"{cmd[0]}: {exc.strerror or exc}\n")
        sys.exit(127)
    except PermissionError as exc:
        sys.stderr.write(f"{cmd[0]}: {exc.strerror or exc}\n")
        sys.exit(126)

    try:
        rc = proc.wait(timeout=effective)
    except subprocess.TimeoutExpired:
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        escalated = kill_group(proc, grace)
        mode = "SIGTERM+SIGKILL" if escalated else "SIGTERM"
        reason = "total refresh budget" if remaining < step_timeout else f"step timeout {step_timeout:g}s"
        sys.stderr.write(
            f"TIMEOUT {step_name}: exceeded {effective:g}s ({reason}); "
            f"terminated process group {proc.pid} via {mode}\n"
        )
        sys.exit(124)

    sys.exit(128 + (-rc) if rc < 0 else rc)

main()
' "$r_name" "$r_timeout" "$REFRESH_DEADLINE" "$KILL_GRACE" "$@"
}
step() {  # step <名字> <超时秒> <命令…>：失败或超时只记下，不中断
    name=$1; timeout_s=$2; shift 2
    CURRENT_STEP_NAME=$name
    CURRENT_STEP_TIMEOUT=$timeout_s
    printf '== %s %s\n' "$(date '+%F %T')" "$name" >> "$log"
    rc=0
    case "$1" in
        bloggers|ingest|brief|build)
            "$@" >> "$log" 2>&1 || rc=$?
            ;;
        *)
            run_with_timeout "$name" "$timeout_s" "$@" >> "$log" 2>&1 || rc=$?
            ;;
    esac
    if [ "$rc" -eq 0 ]; then
        printf 'ok   %s\n' "$name"
    elif [ "$rc" -eq 124 ]; then
        printf 'FAIL %s (timeout, see %s)\n' "$name" "$log"
        failed="$failed $name"
    else
        printf 'FAIL %s (see %s)\n' "$name" "$log"
        failed="$failed $name"
    fi
}
optional_step() {  # 可选降级步骤：失败/超时/缺配置只记日志，绝不写入 failed、绝不阻断 :05 发布
    name=$1; timeout_s=$2; shift 2
    CURRENT_STEP_NAME=$name
    CURRENT_STEP_TIMEOUT=$timeout_s
    printf '== %s %s\n' "$(date '+%F %T')" "$name" >> "$log"
    rc=0
    case "$1" in
        bloggers|ingest|brief|build)
            "$@" >> "$log" 2>&1 || rc=$?
            ;;
        *)
            run_with_timeout "$name" "$timeout_s" "$@" >> "$log" 2>&1 || rc=$?
            ;;
    esac
    if [ "$rc" -eq 0 ]; then
        printf 'ok   %s\n' "$name"
    elif [ "$rc" -eq 124 ]; then
        printf 'WARN %s (degraded, timeout, see %s)\n' "$name" "$log"
    else
        printf 'WARN %s (degraded, see %s)\n' "$name" "$log"
    fi
}
ingest() {
    out=var/rebang/in/ingest.json
    rc=0
    if [ "$fetch" = 1 ]; then
        run_with_timeout "$CURRENT_STEP_NAME" "$CURRENT_STEP_TIMEOUT" "$PY" -m rebang.ingest --db tg.db --media-root . --out "$out.tmp" || rc=$?
    else
        run_with_timeout "$CURRENT_STEP_NAME" "$CURRENT_STEP_TIMEOUT" "$PY" -m rebang.ingest --db tg.db --media-root . --no-fetch --out "$out.tmp" || rc=$?
    fi
    if [ "$rc" -ne 0 ]; then
        rm -f "$out.tmp"
        return "$rc"
    fi
    mv -f "$out.tmp" "$out"
}
bloggers() {
    # X 由 CLI 只读本地收件箱（发布器）或旧转储（手工），没有包时也输出来源状态。
    platforms=blog,wechat,jike,youtube,x,weibo
    weibo_cookie=${REBANG_WEIBO_COOKIE-$HOME/.config/rebang/weibo-cookie.txt}
    weibo_out=${REBANG_WEIBO_OUTPUT:-var/rebang/weibo-crawler}
    # 只检查文件是否存在，缺配置或显式置空也由适配器记录状态。
    if [ -n "$weibo_cookie" ] && [ -f "$weibo_cookie" ]; then
        mkdir -p "$weibo_out"
    fi
    run_with_timeout "$CURRENT_STEP_NAME" "$CURRENT_STEP_TIMEOUT" \
        "$PY" -m rebang.bloggers --out var/rebang/in/bloggers.json --platform "$platforms" \
        --weibo-cookie-file "$weibo_cookie" --weibo-output "$weibo_out" --translate-engine cache
}
brief() {
    # 与本机翻译任务读同一个 key 文件、用同一套私有文件校验；key 与可选网关配置只进简报进程的环境，不进参数、日志和其他步骤。
    # 文件缺失、为空或不合规时保持原环境（发布器里没有 key），由 rebang.brief 记 api_key_missing 或保留 DeepSeek。
    brief_key=$(run_with_timeout brief-key 30 "$PY" -c '
import sys
from rebang.private_file import PrivateFileError, read_private
try:
    print(read_private(sys.argv[1]).strip())
except PrivateFileError as exc:
    sys.exit(f"brief key file rejected: {exc.code}")
' "${HOME:-}/.config/rebang/deepseek-api-key") || brief_key=''
    gw_url='' gw_token='' gw_tr_model='' gw_br_model=''
    gw_file="${HOME:-}/.config/rebang/ai-gateway.env"
    if [ -e "$gw_file" ] || [ -L "$gw_file" ]; then
        gw_lines=$(run_with_timeout brief-gw 30 "$PY" -c '
import sys
from rebang.private_file import PrivateFileError, read_private
keys = (
    "REBANG_AI_GATEWAY_URL",
    "REBANG_AI_GATEWAY_TOKEN",
    "REBANG_AI_GATEWAY_TRANSLATE_MODEL",
    "REBANG_AI_GATEWAY_BRIEF_MODEL",
)
try:
    text = read_private(sys.argv[1])
except PrivateFileError as exc:
    sys.exit(f"brief gateway env file rejected: {exc.code}")
vals = {}
for raw in text.splitlines():
    line = raw.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    k, v = k.strip(), v.strip()
    if k in keys and v:
        vals[k] = v
for k in keys:
    print("v:" + vals.get(k, ""))
' "$gw_file") || gw_lines=''
        if [ -n "$gw_lines" ]; then
            {
                IFS= read -r gw_url || true
                IFS= read -r gw_token || true
                IFS= read -r gw_tr_model || true
                IFS= read -r gw_br_model || true
            } <<EOF
$gw_lines
EOF
            gw_url=${gw_url#v:}
            gw_token=${gw_token#v:}
            gw_tr_model=${gw_tr_model#v:}
            gw_br_model=${gw_br_model#v:}
        fi
    fi
    (
        export REBANG_TRANSLATE_API_KEY=${brief_key:-${REBANG_TRANSLATE_API_KEY-}}
        export REBANG_AI_GATEWAY_URL=${gw_url:-${REBANG_AI_GATEWAY_URL-}}
        export REBANG_AI_GATEWAY_TOKEN=${gw_token:-${REBANG_AI_GATEWAY_TOKEN-}}
        export REBANG_AI_GATEWAY_TRANSLATE_MODEL=${gw_tr_model:-${REBANG_AI_GATEWAY_TRANSLATE_MODEL-}}
        export REBANG_AI_GATEWAY_BRIEF_MODEL=${gw_br_model:-${REBANG_AI_GATEWAY_BRIEF_MODEL-}}
        run_with_timeout "$CURRENT_STEP_NAME" "$CURRENT_STEP_TIMEOUT" \
            "$PY" -m rebang.brief --in var/rebang/in --archive-dir var/rebang/brief-archive \
            --state-dir var/rebang/brief-state --log var/rebang/logs/brief.jsonl
    )
}
build() {
    tmp=site-v11.tmp-$$
    rm -rf "$tmp"
    rc=0
    # step 在 || 里调用本函数，set -e 不生效：每步失败都要显式返回，不能轮换 site-v11
    run_with_timeout "$CURRENT_STEP_NAME" "$CURRENT_STEP_TIMEOUT" \
        "$PY" -m rebang.site --in var/rebang/in --out "$tmp" --hot-archive var/rebang/hotsearch-archive --public-base "$BASE" --brief-archive var/rebang/brief-archive || rc=$?
    if [ "$rc" -ne 0 ]; then
        rm -rf "$tmp"
        return "$rc"
    fi
    [ -f "$tmp/index.html" ] && [ -f "$tmp/data/meta.json" ] || { rm -rf "$tmp"; return 1; }
    rm -rf site-v11.prev
    # .prev 删不掉时 mv 会把旧站挪进它里面，必须先停
    [ ! -e site-v11.prev ] || { rm -rf "$tmp"; return 1; }
    if [ -d site-v11 ]; then mv site-v11 site-v11.prev || { rm -rf "$tmp"; return 1; }; fi
    mv "$tmp" site-v11 || { [ -d site-v11.prev ] && [ ! -e site-v11 ] && mv site-v11.prev site-v11; rm -rf "$tmp"; return 1; }
}
start=$(date '+%F %T %z')
if [ "$fetch" = 1 ]; then
    step tgmeta "$STEP_TIMEOUT_TGMETA" "$PY" -m rebang.tgmeta
    step hotsearch "$STEP_TIMEOUT_HOTSEARCH" "$PY" -m rebang.hotsearch --out var/rebang/in/hotsearch.json --live --archive var/rebang/hotsearch-archive
    step bloggers "$STEP_TIMEOUT_BLOGGERS" bloggers
fi
step ingest "$STEP_TIMEOUT_INGEST" ingest
if [ "$fetch" = 1 ]; then
    optional_step brief "$STEP_TIMEOUT_BRIEF" brief
fi
step build "$STEP_TIMEOUT_BUILD" build
printf '{"start": "%s", "end": "%s", "failed": "%s", "log": "%s"}\n' "$start" "$(date '+%F %T %z')" "${failed# }" "$log" > "$status"
find var/rebang/logs -name 'refresh-*.log' -mtime +7 -delete 2>/dev/null || true
[ -z "$failed" ]

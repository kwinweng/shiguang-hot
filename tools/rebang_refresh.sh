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
REFRESH_TOTAL_TIMEOUT=${REBANG_REFRESH_TOTAL_TIMEOUT:-2400}
STEP_TIMEOUT_TGMETA=${REBANG_STEP_TIMEOUT_TGMETA:-720}
STEP_TIMEOUT_HOTSEARCH=${REBANG_STEP_TIMEOUT_HOTSEARCH:-120}
STEP_TIMEOUT_BLOGGERS=${REBANG_STEP_TIMEOUT_BLOGGERS:-1080}
STEP_TIMEOUT_INGEST=${REBANG_STEP_TIMEOUT_INGEST:-360}
STEP_TIMEOUT_BRIEF=${REBANG_STEP_TIMEOUT_BRIEF:-300}
STEP_TIMEOUT_BUILD=${REBANG_STEP_TIMEOUT_BUILD:-300}
BUILD_RESERVE=${REBANG_BUILD_RESERVE_SECONDS-}
KILL_GRACE=${REBANG_KILL_GRACE_SECONDS:-3}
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
probe_start=$(date +%s)
SUPERVISOR_PID=''
BRIEF_TMP_FILE=''
handle_shell_signal() {
    sig=$1
    trap '' TERM INT HUP
    if [ -n "$SUPERVISOR_PID" ]; then
        kill -TERM "$SUPERVISOR_PID" 2>/dev/null || true
        wait "$SUPERVISOR_PID" 2>/dev/null || true
    fi
    if [ -n "$BRIEF_TMP_FILE" ]; then
        rm -f "$BRIEF_TMP_FILE" 2>/dev/null || true
    fi
    exit $((128 + sig))
}
trap 'handle_shell_signal 15' TERM
trap 'handle_shell_signal 2' INT
trap 'handle_shell_signal 1' HUP
probe_candidate() {
    cand=$1
    if [ -x /usr/bin/python3 ]; then
        /usr/bin/python3 -c '
import os, signal, subprocess, sys, time

def kill_group(proc, wait_grace=0.2):
    pgid = proc.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    end = time.monotonic() + wait_grace
    while time.monotonic() < end:
        if proc.poll() is None:
            try:
                proc.wait(timeout=min(0.05, max(0.0, end - time.monotonic())))
            except subprocess.TimeoutExpired:
                pass
        if proc.poll() is not None:
            try:
                os.killpg(pgid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(min(0.05, max(0.0, end - time.monotonic())))
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    if proc.poll() is None:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
    kill_end = time.monotonic() + 2.0
    while time.monotonic() < kill_end:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            break
        time.sleep(0.02)

def main():
    cand = sys.argv[1]
    state = {"sig": None}
    class _Sig(BaseException):
        pass
    def on_sig(signum, _frame):
        state["sig"] = signum
        raise _Sig()
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, on_sig)
    try:
        proc = subprocess.Popen(
            [cand, "-c", "import os, signal, subprocess, sys; sys.stdout.write(\"OK3\" if sys.version_info >= (3, 7) else \"\")"],
            start_new_session=True,
            close_fds=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        sys.exit(1)
    try:
        out, _ = proc.communicate(timeout=1.0)
    except (_Sig, subprocess.TimeoutExpired):
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(s, signal.SIG_IGN)
        kill_group(proc)
        sys.exit(128 + state["sig"] if state["sig"] is not None else 124)
    # Also ensure no stray background descendant survived in the probe session.
    try:
        os.killpg(proc.pid, 0)
    except (ProcessLookupError, PermissionError):
        pass
    else:
        kill_group(proc)
    sys.exit(0 if proc.returncode == 0 and out == b"OK3" else 1)

main()
' "$cand" &
        SUPERVISOR_PID=$!
        p_rc=0
        wait "$SUPERVISOR_PID" || p_rc=$?
        SUPERVISOR_PID=''
        return "$p_rc"
    fi
    probe_tmp=$(mktemp "${TMPDIR:-/tmp}/rebang-probe.XXXXXX") || return 1
    if command -v setsid >/dev/null 2>&1; then
        setsid "$cand" -c 'import os, signal, subprocess, sys; sys.stdout.write("OK3" if sys.version_info >= (3, 7) else "")' >"$probe_tmp" 2>/dev/null 9>&- &
        cpid=$!
        (
            trap 'kill "$spid" 2>/dev/null || true; exit 0' TERM INT HUP
            sleep 1 &
            spid=$!
            wait "$spid" 2>/dev/null || exit 0
            kill -TERM -- "-$cpid" 2>/dev/null || true
            sleep 1 &
            spid=$!
            wait "$spid" 2>/dev/null || exit 0
            kill -KILL -- "-$cpid" 2>/dev/null || true
        ) >/dev/null 2>&1 9>&- &
        wpid=$!
        wait "$cpid" 2>/dev/null || true
        kill -TERM "$wpid" 2>/dev/null || true
        wait "$wpid" 2>/dev/null || true
        kill -KILL -- "-$cpid" 2>/dev/null || true
    else
        "$cand" -c 'import os, signal, subprocess, sys; sys.stdout.write("OK3" if sys.version_info >= (3, 7) else "")' >"$probe_tmp" 2>/dev/null 9>&- &
        cpid=$!
        wait "$cpid" 2>/dev/null || true
    fi
    out=$(cat "$probe_tmp" 2>/dev/null || true)
    rm -f "$probe_tmp"
    [ "$out" = "OK3" ]
}
resolve_timeout_python() {
    # Prefer standard python3 before $PY so a hanging/stubbed BOX_PYTHON cannot stall probing.
    for cand in "${REBANG_TIMEOUT_PYTHON:-}" python3 /usr/bin/python3 "$PY"; do
        [ -n "$cand" ] || continue
        if probe_candidate "$cand"; then
            TIMEOUT_PY=$cand
            return 0
        fi
    done
    return 1
}
TIMEOUT_PY=''
resolve_timeout_python || {
    echo 'rebang refresh requires Python 3.7+ for step timeout supervision' >&2
    exit 2
}
probe_elapsed=$(( $(date +%s) - probe_start ))
[ "$probe_elapsed" -ge 0 ] || probe_elapsed=0
BUDGET_LINE=$("$TIMEOUT_PY" -c '
import math, sys, time
bounds = {
    "REBANG_REFRESH_TOTAL_TIMEOUT": (0.0, 7200.0, False),
    "REBANG_STEP_TIMEOUT_TGMETA": (0.0, 3600.0, False),
    "REBANG_STEP_TIMEOUT_HOTSEARCH": (0.0, 3600.0, False),
    "REBANG_STEP_TIMEOUT_BLOGGERS": (0.0, 3600.0, False),
    "REBANG_STEP_TIMEOUT_INGEST": (0.0, 3600.0, False),
    "REBANG_STEP_TIMEOUT_BRIEF": (0.0, 3600.0, False),
    "REBANG_STEP_TIMEOUT_BUILD": (0.0, 3600.0, False),
    "REBANG_KILL_GRACE_SECONDS": (0.0, 30.0, True),
}
vals = {}
for pair in sys.argv[2:-1]:
    name, raw = pair.split("=", 1)
    lo, hi, allow_zero = bounds[name]
    try:
        val = float(raw)
    except ValueError:
        sys.exit(f"invalid timeout {name}={raw!r}: must be a number")
    too_low = val < lo if allow_zero else val <= lo
    if not math.isfinite(val) or too_low or val > hi:
        op = ">=" if allow_zero else ">"
        sys.exit(f"invalid timeout {name}={raw!r}: must be {op} {lo:g} and <= {hi:g}")
    vals[name] = val
total = vals["REBANG_REFRESH_TOTAL_TIMEOUT"]
raw_reserve = sys.argv[-1].split("=", 1)[1]
if raw_reserve == "":
    reserve = min(120.0, vals["REBANG_STEP_TIMEOUT_BUILD"], total * 0.25)
else:
    try:
        reserve = float(raw_reserve)
    except ValueError:
        sys.exit(f"invalid timeout REBANG_BUILD_RESERVE_SECONDS={raw_reserve!r}: must be a number")
    if not math.isfinite(reserve) or reserve < 0.0 or reserve > 1800.0 or (reserve >= total and reserve > 0.0):
        sys.exit(f"invalid timeout REBANG_BUILD_RESERVE_SECONDS={raw_reserve!r}: must be >= 0, <= 1800 and < total")
probe_elapsed = max(0.0, float(sys.argv[1]))
now = time.clock_gettime(time.CLOCK_MONOTONIC) if hasattr(time, "clock_gettime") else time.time()
refresh_deadline = now + max(0.0, total - probe_elapsed)
pre_build_deadline = refresh_deadline - reserve
# Reserve worst-case kill grace + teardown slack before pre_build_deadline so optional steps cannot eat build reserve.
optional_deadline = pre_build_deadline - (vals["REBANG_KILL_GRACE_SECONDS"] + 0.15 if reserve > 0.0 else 0.0)
sys.stdout.write(f"{refresh_deadline:.6f} {pre_build_deadline:.6f} {optional_deadline:.6f}")
' \
    "$probe_elapsed" \
    "REBANG_REFRESH_TOTAL_TIMEOUT=$REFRESH_TOTAL_TIMEOUT" \
    "REBANG_STEP_TIMEOUT_TGMETA=$STEP_TIMEOUT_TGMETA" \
    "REBANG_STEP_TIMEOUT_HOTSEARCH=$STEP_TIMEOUT_HOTSEARCH" \
    "REBANG_STEP_TIMEOUT_BLOGGERS=$STEP_TIMEOUT_BLOGGERS" \
    "REBANG_STEP_TIMEOUT_INGEST=$STEP_TIMEOUT_INGEST" \
    "REBANG_STEP_TIMEOUT_BRIEF=$STEP_TIMEOUT_BRIEF" \
    "REBANG_STEP_TIMEOUT_BUILD=$STEP_TIMEOUT_BUILD" \
    "REBANG_KILL_GRACE_SECONDS=$KILL_GRACE" \
    "REBANG_BUILD_RESERVE_SECONDS=$BUILD_RESERVE")
IFS=' ' read -r REFRESH_DEADLINE PRE_BUILD_DEADLINE OPTIONAL_DEADLINE <<EOF
$BUDGET_LINE
EOF
log=var/rebang/logs/refresh-$(date +%Y%m%dT%H%M%S).log
status=var/rebang/logs/last-refresh.json
failed=''
run_with_timeout() {  # run_with_timeout <步骤名> <步超时秒> <截止单调时钟> <命令…>：跨平台硬超时并回收整个子进程组
    r_name=$1; r_timeout=$2; r_deadline=$3; shift 3
    trap 'handle_shell_signal 15' TERM
    trap 'handle_shell_signal 2' INT
    trap 'handle_shell_signal 1' HUP
    r_code='
import os, signal, subprocess, sys, time

class _Signaled(BaseException):
    def __init__(self, signum):
        self.signum = signum

def now_mono():
    return time.clock_gettime(time.CLOCK_MONOTONIC) if hasattr(time, "clock_gettime") else time.time()

def kill_group(proc, wait_grace, state):
    pgid = proc.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    urgent_cap = min(0.5, max(0.0, wait_grace))
    end = time.monotonic() + (urgent_cap if state["urgent"] else max(0.0, wait_grace))
    while True:
        if state["urgent"]:
            end = min(end, time.monotonic() + urgent_cap)
        now = time.monotonic()
        if now >= end:
            break
        if proc.poll() is None:
            try:
                proc.wait(timeout=min(0.05, max(0.0, end - now)))
            except subprocess.TimeoutExpired:
                pass
        if proc.poll() is not None:
            try:
                os.killpg(pgid, 0)
            except (ProcessLookupError, PermissionError):
                return False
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
        kill_end = time.monotonic() + 2.0
        while time.monotonic() < kill_end:
            try:
                os.killpg(pgid, 0)
            except (ProcessLookupError, PermissionError):
                break
            time.sleep(0.02)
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
    state = {"signal": None, "urgent": False, "waiting": False}

    def on_signal(signum, _frame):
        if state["signal"] is None:
            state["signal"] = signum
        state["urgent"] = True
        if state["waiting"]:
            state["waiting"] = False
            raise _Signaled(signum)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, on_signal)

    try:
        proc = subprocess.Popen(cmd, start_new_session=True)
    except FileNotFoundError as exc:
        sys.stderr.write(f"{cmd[0]}: {exc.strerror or exc}\n")
        sys.exit(127)
    except PermissionError as exc:
        sys.stderr.write(f"{cmd[0]}: {exc.strerror or exc}\n")
        sys.exit(126)

    if state["signal"] is not None:
        kill_group(proc, grace, state)
        sys.exit(128 + state["signal"])

    try:
        state["waiting"] = True
        rc = proc.wait(timeout=effective)
        state["waiting"] = False
    except _Signaled as exc:
        state["waiting"] = False
        kill_group(proc, grace, state)
        sys.exit(128 + exc.signum)
    except subprocess.TimeoutExpired:
        state["waiting"] = False
        escalated = kill_group(proc, grace, state)
        mode = "SIGTERM+SIGKILL" if escalated else "SIGTERM"
        reason = "total refresh budget" if remaining < step_timeout else f"step timeout {step_timeout:g}s"
        sys.stderr.write(
            f"TIMEOUT {step_name}: exceeded {effective:g}s ({reason}); "
            f"terminated process group {proc.pid} via {mode}\n"
        )
        if state["signal"] is not None:
            sys.exit(128 + state["signal"])
        sys.exit(124)

    if state["signal"] is not None:
        sys.exit(128 + state["signal"])
    sys.exit(128 + (-rc) if rc < 0 else rc)

main()
'
    if [ "${USE_BRIEF_ENV:-0}" = 1 ]; then
        REBANG_TRANSLATE_API_KEY=$b_api_key \
        REBANG_AI_GATEWAY_URL=$b_gw_url \
        REBANG_AI_GATEWAY_TOKEN=$b_gw_token \
        REBANG_AI_GATEWAY_TRANSLATE_MODEL=$b_gw_tr_model \
        REBANG_AI_GATEWAY_BRIEF_MODEL=$b_gw_br_model \
            "$TIMEOUT_PY" -c "$r_code" "$r_name" "$r_timeout" "$r_deadline" "$KILL_GRACE" "$@" &
    else
        "$TIMEOUT_PY" -c "$r_code" "$r_name" "$r_timeout" "$r_deadline" "$KILL_GRACE" "$@" &
    fi
    SUPERVISOR_PID=$!
    r_rc=0
    wait "$SUPERVISOR_PID" || r_rc=$?
    SUPERVISOR_PID=''
    return "$r_rc"
}
step() {  # step <名字> <超时秒> <截止单调时钟> <命令…>：失败或超时只记下，不中断
    name=$1; timeout_s=$2; deadline_s=$3; shift 3
    CURRENT_STEP_NAME=$name
    CURRENT_STEP_TIMEOUT=$timeout_s
    CURRENT_STEP_DEADLINE=$deadline_s
    printf '== %s %s\n' "$(date '+%F %T')" "$name" >> "$log"
    rc=0
    case "$1" in
        hotsearch|bloggers|ingest|brief|build)
            "$@" >> "$log" 2>&1 || rc=$?
            ;;
        *)
            run_with_timeout "$name" "$timeout_s" "$deadline_s" "$@" >> "$log" 2>&1 || rc=$?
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
    name=$1; timeout_s=$2; deadline_s=$3; shift 3
    CURRENT_STEP_NAME=$name
    CURRENT_STEP_TIMEOUT=$timeout_s
    CURRENT_STEP_DEADLINE=$deadline_s
    printf '== %s %s\n' "$(date '+%F %T')" "$name" >> "$log"
    rc=0
    case "$1" in
        hotsearch|bloggers|ingest|brief|build)
            "$@" >> "$log" 2>&1 || rc=$?
            ;;
        *)
            run_with_timeout "$name" "$timeout_s" "$deadline_s" "$@" >> "$log" 2>&1 || rc=$?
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
hotsearch() {
    out=var/rebang/in/hotsearch.json
    tmp="$out.tmp-$$"
    rm -f "$tmp"
    rc=0
    run_with_timeout "$CURRENT_STEP_NAME" "$CURRENT_STEP_TIMEOUT" "$CURRENT_STEP_DEADLINE" \
        "$PY" -m rebang.hotsearch --out "$tmp" --live --archive var/rebang/hotsearch-archive || rc=$?
    if [ "$rc" -ne 0 ]; then
        rm -f "$tmp"
        return "$rc"
    fi
    if [ -f "$tmp" ]; then
        mv -f "$tmp" "$out"
    fi
}
ingest() {
    out=var/rebang/in/ingest.json
    rc=0
    if [ "$fetch" = 1 ]; then
        run_with_timeout "$CURRENT_STEP_NAME" "$CURRENT_STEP_TIMEOUT" "$CURRENT_STEP_DEADLINE" "$PY" -m rebang.ingest --db tg.db --media-root . --out "$out.tmp" || rc=$?
    else
        run_with_timeout "$CURRENT_STEP_NAME" "$CURRENT_STEP_TIMEOUT" "$CURRENT_STEP_DEADLINE" "$PY" -m rebang.ingest --db tg.db --media-root . --no-fetch --out "$out.tmp" || rc=$?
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
    run_with_timeout "$CURRENT_STEP_NAME" "$CURRENT_STEP_TIMEOUT" "$CURRENT_STEP_DEADLINE" \
        "$PY" -m rebang.bloggers --out var/rebang/in/bloggers.json --platform "$platforms" \
        --weibo-cookie-file "$weibo_cookie" --weibo-output "$weibo_out" --translate-engine cache
}
brief() {
    # 与本机翻译任务读同一个 key 文件、用同一套私有文件校验；key 与可选网关配置只进简报进程的环境，不进参数、日志和其他步骤。
    # 文件缺失、为空或不合规时保持原环境（发布器里没有 key），由 rebang.brief 记 api_key_missing 或保留 DeepSeek。
    # 严禁在子 shell 中阻塞运行监督器，确保直接对刷新 shell PID 发 TERM/HUP 可立即转发终止简报进程组。
    brief_key=''
    BRIEF_TMP_FILE=$(umask 077 && mktemp "${TMPDIR:-/tmp}/rebang-brief-key.XXXXXX") || BRIEF_TMP_FILE=''
    if [ -n "$BRIEF_TMP_FILE" ]; then
        if run_with_timeout brief-key 30 "$CURRENT_STEP_DEADLINE" "$PY" -c '
import sys
from rebang.private_file import PrivateFileError, read_private
try:
    print(read_private(sys.argv[1]).strip())
except PrivateFileError as exc:
    sys.exit(f"brief key file rejected: {exc.code}")
' "${HOME:-}/.config/rebang/deepseek-api-key" >"$BRIEF_TMP_FILE"; then
            brief_key=$(cat "$BRIEF_TMP_FILE")
        fi
        rm -f "$BRIEF_TMP_FILE"
        BRIEF_TMP_FILE=''
    fi
    gw_url='' gw_token='' gw_tr_model='' gw_br_model=''
    gw_file="${HOME:-}/.config/rebang/ai-gateway.env"
    if [ -e "$gw_file" ] || [ -L "$gw_file" ]; then
        gw_lines=''
        BRIEF_TMP_FILE=$(umask 077 && mktemp "${TMPDIR:-/tmp}/rebang-brief-gw.XXXXXX") || BRIEF_TMP_FILE=''
        if [ -n "$BRIEF_TMP_FILE" ]; then
            if run_with_timeout brief-gw 30 "$CURRENT_STEP_DEADLINE" "$PY" -c '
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
' "$gw_file" >"$BRIEF_TMP_FILE"; then
                gw_lines=$(cat "$BRIEF_TMP_FILE")
            fi
            rm -f "$BRIEF_TMP_FILE"
            BRIEF_TMP_FILE=''
        fi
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
    b_api_key=${brief_key:-${REBANG_TRANSLATE_API_KEY-}}
    b_gw_url=${gw_url:-${REBANG_AI_GATEWAY_URL-}}
    b_gw_token=${gw_token:-${REBANG_AI_GATEWAY_TOKEN-}}
    b_gw_tr_model=${gw_tr_model:-${REBANG_AI_GATEWAY_TRANSLATE_MODEL-}}
    b_gw_br_model=${gw_br_model:-${REBANG_AI_GATEWAY_BRIEF_MODEL-}}
    USE_BRIEF_ENV=1
    brief_rc=0
    run_with_timeout "$CURRENT_STEP_NAME" "$CURRENT_STEP_TIMEOUT" "$CURRENT_STEP_DEADLINE" \
        "$PY" -m rebang.brief --in var/rebang/in --archive-dir var/rebang/brief-archive \
        --state-dir var/rebang/brief-state --log var/rebang/logs/brief.jsonl || brief_rc=$?
    USE_BRIEF_ENV=0
    unset brief_key gw_lines gw_url gw_token gw_tr_model gw_br_model b_api_key b_gw_url b_gw_token b_gw_tr_model b_gw_br_model
    return "$brief_rc"
}
build() {
    tmp=site-v11.tmp-$$
    rm -rf "$tmp"
    rc=0
    # step 在 || 里调用本函数，set -e 不生效：每步失败都要显式返回，不能轮换 site-v11
    run_with_timeout "$CURRENT_STEP_NAME" "$CURRENT_STEP_TIMEOUT" "$CURRENT_STEP_DEADLINE" \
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
    step tgmeta "$STEP_TIMEOUT_TGMETA" "$PRE_BUILD_DEADLINE" "$PY" -m rebang.tgmeta
    step hotsearch "$STEP_TIMEOUT_HOTSEARCH" "$PRE_BUILD_DEADLINE" hotsearch
    step bloggers "$STEP_TIMEOUT_BLOGGERS" "$PRE_BUILD_DEADLINE" bloggers
fi
step ingest "$STEP_TIMEOUT_INGEST" "$PRE_BUILD_DEADLINE" ingest
if [ "$fetch" = 1 ]; then
    optional_step brief "$STEP_TIMEOUT_BRIEF" "$OPTIONAL_DEADLINE" brief
fi
step build "$STEP_TIMEOUT_BUILD" "$REFRESH_DEADLINE" build
printf '{"start": "%s", "end": "%s", "failed": "%s", "log": "%s"}\n' "$start" "$(date '+%F %T %z')" "${failed# }" "$log" > "$status"
find var/rebang/logs -name 'refresh-*.log' -mtime +7 -delete 2>/dev/null || true
[ -z "$failed" ]

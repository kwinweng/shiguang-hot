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
log=var/rebang/logs/refresh-$(date +%Y%m%dT%H%M%S).log
status=var/rebang/logs/last-refresh.json
failed=''
step() {  # step <名字> <命令…>：失败只记下，不中断
    name=$1; shift
    printf '== %s %s\n' "$(date '+%F %T')" "$name" >> "$log"
    if "$@" >> "$log" 2>&1; then printf 'ok   %s\n' "$name"; else printf 'FAIL %s (see %s)\n' "$name" "$log"; failed="$failed $name"; fi
}
optional_step() {  # 可选降级步骤：失败/超时/缺配置只记日志，绝不写入 failed、绝不阻断 :05 发布
    name=$1; shift
    printf '== %s %s\n' "$(date '+%F %T')" "$name" >> "$log"
    if "$@" >> "$log" 2>&1; then printf 'ok   %s\n' "$name"; else printf 'WARN %s (degraded, see %s)\n' "$name" "$log"; fi
}
ingest() {
    out=var/rebang/in/ingest.json
    if [ "$fetch" = 1 ]; then "$PY" -m rebang.ingest --db tg.db --media-root . --out "$out.tmp"; else "$PY" -m rebang.ingest --db tg.db --media-root . --no-fetch --out "$out.tmp"; fi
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
    "$PY" -m rebang.bloggers --out var/rebang/in/bloggers.json --platform "$platforms" \
        --weibo-cookie-file "$weibo_cookie" --weibo-output "$weibo_out" --translate-engine cache
}
brief() {
    # 与本机翻译任务读同一个 key 文件、用同一套私有文件校验；key 与可选网关配置只进简报进程的环境，不进参数、日志和其他步骤。
    # 文件缺失、为空或不合规时保持原环境（发布器里没有 key），由 rebang.brief 记 api_key_missing 或保留 DeepSeek。
    brief_key=$("$PY" -c '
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
        gw_lines=$("$PY" -c '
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
    REBANG_TRANSLATE_API_KEY=${brief_key:-${REBANG_TRANSLATE_API_KEY-}} \
    REBANG_AI_GATEWAY_URL=${gw_url:-${REBANG_AI_GATEWAY_URL-}} \
    REBANG_AI_GATEWAY_TOKEN=${gw_token:-${REBANG_AI_GATEWAY_TOKEN-}} \
    REBANG_AI_GATEWAY_TRANSLATE_MODEL=${gw_tr_model:-${REBANG_AI_GATEWAY_TRANSLATE_MODEL-}} \
    REBANG_AI_GATEWAY_BRIEF_MODEL=${gw_br_model:-${REBANG_AI_GATEWAY_BRIEF_MODEL-}} \
        "$PY" -m rebang.brief --in var/rebang/in --archive-dir var/rebang/brief-archive \
        --state-dir var/rebang/brief-state --log var/rebang/logs/brief.jsonl
}
longform_points() {
    # 默认关闭（依赖 var/rebang/longform-points/ENABLED）；密钥在 Python 内由 private_file 直读，不经 shell。
    "$PY" -m rebang.longform_points --site-data site-v11/data \
        --archive-dir var/rebang/longform-points \
        --log var/rebang/logs/longform-points.jsonl \
        --logs-dir var/rebang/logs
}
build() {
    tmp=site-v11.tmp-$$
    rm -rf "$tmp"
    # step 在 if 里调用本函数，set -e 不生效：每步失败都要显式返回，不能轮换 site-v11
    "$PY" -m rebang.site --in var/rebang/in --out "$tmp" --hot-archive var/rebang/hotsearch-archive --public-base "$BASE" --brief-archive var/rebang/brief-archive --longform-points-archive var/rebang/longform-points || { rm -rf "$tmp"; return 1; }
    [ -f "$tmp/index.html" ] && [ -f "$tmp/data/meta.json" ] || { rm -rf "$tmp"; return 1; }
    rm -rf site-v11.prev
    # .prev 删不掉时 mv 会把旧站挪进它里面，必须先停
    [ ! -e site-v11.prev ] || { rm -rf "$tmp"; return 1; }
    if [ -d site-v11 ]; then mv site-v11 site-v11.prev || { rm -rf "$tmp"; return 1; }; fi
    mv "$tmp" site-v11 || { [ -d site-v11.prev ] && [ ! -e site-v11 ] && mv site-v11.prev site-v11; rm -rf "$tmp"; return 1; }
}
start=$(date '+%F %T %z')
if [ "$fetch" = 1 ]; then
    step tgmeta "$PY" -m rebang.tgmeta
    step hotsearch "$PY" -m rebang.hotsearch --out var/rebang/in/hotsearch.json --live --archive var/rebang/hotsearch-archive
    step bloggers bloggers
fi
step ingest ingest
if [ "$fetch" = 1 ]; then
    optional_step brief brief
    optional_step longform_points longform_points
fi
step build build
printf '{"start": "%s", "end": "%s", "failed": "%s", "log": "%s"}\n' "$start" "$(date '+%F %T %z')" "${failed# }" "$log" > "$status"
find var/rebang/logs -name 'refresh-*.log' -mtime +7 -delete 2>/dev/null || true
[ -z "$failed" ]

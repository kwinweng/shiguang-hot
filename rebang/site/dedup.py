"""频道内跨来源去重与保守同事件折叠（第 5 步）。只用标准库。

双路径规则（宁可漏折、绝不误折；结果 100% 确定性且与输入顺序无关）：
- 只在同一频道内合并；不跨频道（契约「一个来源只进一个频道」，频道归属不变）。
- 路径 1（原有精确规则，5 个新闻频道全开、100% 向后兼容）：
  · 规范化后的链接相同 **且** 原标题（title_key）精确相同；不同来源、整组跨度 ≤ 24 小时。
  · 链接规范化只做明确不改变指向的事：http→https、去 www.（`m.` 等其它子域保留）、去尾 /、t.me/s/ 预览路径；
    去掉明确的追踪参数（全局只去 utm_*、fbclid、gclid 等点击/邮件追踪参数；BBC 的 at_* 只在 bbc.com / bbc.co.uk
    及其子域去；ref_src、si、spm_id_from 等只在 X、YouTube、B 站等对应网站去）；剩下的参数按名字排序，
    同名参数保持原相对顺序；`#` 片段去掉，但以 `/` 或 `!` 开头的（前端路由）保留。路径大小写不动。没有链接或不是 http(s) 的不合。
  · 原标题只去首尾空白、把连续空白合成一个空格；**不改大小写、不改全半角、不去标点**（`100 mW`/`100 MW`、`？`/`。` 都算不同）。
- 路径 2（新增保守跨源同事件折叠，仅限 EVENT_FOLD_CHANNELS 白名单，首期仅 `current`）：
  · 严格文本隔离：只使用已过中文闸门的公开中文 `item['title']` 与 `item['summary'][:200]`，绝不混用原文 `title_key`。
  · 同规范链接不同原标题的条目绝不经路径 2 折叠（防滚动直播页或不同原标题共享模板译文误折）。
  · 文体否决闸：标题命中独家/解析/前瞻/深度/评论/专栏/图集/实测/评测/回顾/直播/实时/汇总/早报/晚报/每日/周报/Live
    或疑问句（如何/为何/为什么/是否应/吗？/意味着什么/末尾问号）直接豁免。
  · 同单位明确数值冲突否决（如 `100 mW` vs `200 mW`、`100 mW` vs `100 MW`、`3.5%` vs `4.2%`）。
  · 精简双阈值：标题共享特异锚点（去虚词中文 2-gram + 英文词 + 带单位数字 + 非发布日±1天日期；排除星期、≤3 位无单位小整数
    及同频道 ±24h 窗口高 DF 泛词 `DF >= max(5, ceil(N * 0.15))`）满足 `>= 2` 个独立锚点，且 `标题 + 摘要前 200 字`
    综合 Jaccard `>= EVENT_JACCARD_THRESHOLD`。
- 单遍确定性全连接贪心聚类：按 `(published_at, id, source_id, url)` 排序逐条加入第一个满足全连接、不同来源、
  整组跨度 ≤ 24h、无文体否决的已有组，否则自成一组（不做传递闭包、不做事后合并）。
- 主条择优：纯路径 1 组保持原有 `#88` 兼容择优；路径 2 组按
  `(id in preferred, fold_preferred, 非空中文摘要, published_at_utc, id)` 择优，忽略遗留 `highlight`，不按配图抢主条。
"""
from collections import Counter
from decimal import Decimal, InvalidOperation
import math
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

WINDOW = timedelta(hours=24)
BEIJING = timezone(timedelta(hours=8))
EVENT_FOLD_CHANNELS = frozenset({'current'})
EVENT_MIN_SHARED_SPEC = 2
EVENT_JACCARD_THRESHOLD = 0.15
EVENT_SUMMARY_CHARS = 200

# 路径 2 文体否决闸：深度/观点/回顾/直播/汇总/设问类标题直接豁免
_VETO_ZH = (
    '独家', '解析', '前瞻', '深度', '评论', '专栏', '图集', '实测', '评测',
    '回顾', '直播', '实时', '汇总', '早报', '晚报', '每日', '周报',
    '如何', '为何', '为什么', '是否应', '吗？', '吗?', '意味着什么',
)
_VETO_LIVE_RE = re.compile(r'(?<![A-Za-z0-9])live(?![A-Za-z0-9])', re.I)

# 中文虚词切分字符（按虚词切段，不跨虚词伪造 2-gram）
_ZH_SPLIT_CHARS = frozenset(
    '的了着过地得在是有和与及或而但却并也都就才仍已将被把让使由从自向往到对于为以因所这那其该此各每某不无非未再更最很太正称说'
)
# 通用报道套话与相对时间词（不作特异锚点）
_ZH_STOP_BIGRAMS = frozenset({
    '表示', '指出', '认为', '宣布', '报道', '消息', '新闻', '事件', '问题',
    '可能', '已经', '正在', '开始', '继续', '要求', '呼吁', '警告', '回应',
    '发表', '举行', '进行', '启动', '引发', '导致', '造成', '出现', '成为',
    '获得', '提供', '支持', '反对', '计划', '预计', '即将', '最新', '目前',
    '此前', '随后', '同时', '此外', '据悉', '官方', '官员', '媒体', '外媒',
    '当地', '地区', '世界', '全球', '国际', '国家', '全国', '方面', '相关',
    '部分', '大量', '多个', '多名', '一起', '一名', '一项', '一个', '一些',
    '今天', '昨天', '明天', '今日', '昨日', '明日', '本周', '上周', '下周',
    '本月', '上月', '下月', '今年', '去年', '明年', '近日', '日前', '近期',
    '周年',
})
_EN_STOP = frozenset({
    'the', 'and', 'for', 'with', 'from', 'that', 'this', 'are', 'was', 'were',
    'has', 'have', 'had', 'will', 'would', 'could', 'should', 'its', 'new',
    'says', 'said', 'after', 'over', 'into', 'more', 'than', 'about', 'what',
    'why', 'how', 'who', 'live', 'news', 'cna', 'bbc', 'dw', 'npr', 'reuters',
    'afp', 'ap', 'world', 'report', 'update',
})

_ZH_CHAR_RE = re.compile(r'[\u4e00-\u9fff]')
_WEEKDAY_RE = re.compile(r'(?:星期|礼拜|周)[一二三四五六日天末]')
_DATE_ZH_RE = re.compile(r'(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]')
_DATE_ISO_RE = re.compile(r'(?<!\d)(?:19|20)\d{2}[-/](\d{1,2})[-/](\d{1,2})(?!\d)')
_EN_TOKEN_RE = re.compile(r'[A-Za-z][A-Za-z0-9._-]*')
_NUM_UNIT_RE = re.compile(
    r'(?<![A-Za-z0-9.])(\d+(?:,\d{3})*(?:\.\d+)?)\s*'
    r'(个百分点|百分点|万亿|亿美元|万美元|美元|欧元|英镑|日元|人民币|港元|亿元|万元|亿|万|千|元|'
    r'公里|千米|公斤|千克|小时|分钟|个月|周年|%|％|'
    r'人|名|岁|年|月|周|天|秒|次|倍|家|艘|架|辆|枚|起|项|条|个|座|米|吨|克|升|桶|度|级|届|'
    r'mW|MW|kW|GW|W|GB|TB|MB|KB|GHz|MHz|Hz|km|mm|cm|kg|mg|ms|nm|USD|EUR|GBP|JPY|CNY|bps)(?![A-Za-z0-9])'
)
_BARE_NUM_RE = re.compile(r'(?<![A-Za-z0-9.])(\d+(?:,\d{3})*(?:\.\d+)?)(?![A-Za-z0-9.])')

# 同量纲明确数值冲突映射：unit -> (canonical_dimension, Decimal scale)
_CONFLICT_UNITS = {
    '%': ('%', Decimal('1')), '％': ('%', Decimal('1')),
    '百分点': ('pp', Decimal('1')), '个百分点': ('pp', Decimal('1')),
    'mW': ('W', Decimal('0.001')), 'W': ('W', Decimal('1')), 'kW': ('W', Decimal('1000')),
    'MW': ('W', Decimal('1000000')), 'GW': ('W', Decimal('1000000000')),
    'KB': ('B', Decimal('1000')), 'MB': ('B', Decimal('1000000')),
    'GB': ('B', Decimal('1000000000')), 'TB': ('B', Decimal('1000000000000')),
    'Hz': ('Hz', Decimal('1')), 'MHz': ('Hz', Decimal('1000000')), 'GHz': ('Hz', Decimal('1000000000')),
    'mm': ('m', Decimal('0.001')), 'cm': ('m', Decimal('0.01')), 'm': ('m', Decimal('1')),
    'km': ('m', Decimal('1000')), '米': ('m', Decimal('1')), '公里': ('m', Decimal('1000')), '千米': ('m', Decimal('1000')),
    'mg': ('g', Decimal('0.001')), 'g': ('g', Decimal('1')), 'kg': ('g', Decimal('1000')),
    '克': ('g', Decimal('1')), '公斤': ('g', Decimal('1000')), '千克': ('g', Decimal('1000')), '吨': ('g', Decimal('1000000')),
    'USD': ('USD', Decimal('1')), '美元': ('USD', Decimal('1')),
    '万美元': ('USD', Decimal('10000')), '亿美元': ('USD', Decimal('100000000')),
    'EUR': ('EUR', Decimal('1')), '欧元': ('EUR', Decimal('1')),
    'GBP': ('GBP', Decimal('1')), '英镑': ('GBP', Decimal('1')),
    'JPY': ('JPY', Decimal('1')), '日元': ('JPY', Decimal('1')),
    'CNY': ('CNY', Decimal('1')), '人民币': ('CNY', Decimal('1')),
    '港元': ('HKD', Decimal('1')),
    'bps': ('bps', Decimal('1')), 'ms': ('ms', Decimal('1')), 'nm': ('nm', Decimal('1')),
    '岁': ('age', Decimal('1')), '级': ('level', Decimal('1')),
    '届': ('edition', Decimal('1')), '周年': ('anniv', Decimal('1')),
}

# 全局追踪参数（白名单，只收明确只用于统计点击来源的）
_TRACKING = re.compile(
    r'^(utm_[a-z0-9_]*|fbclid|gclid|dclid|gbraid|wbraid|msclkid|yclid|twclid|igshid|mc_cid|mc_eid|_hsenc|_hsmi|mkt_tok)$',
    re.I)
_BBC_AT = re.compile(r'^at_[a-z0-9_]*$', re.I)
# 只在特定网站（含子域）去掉的参数：别的网站上同名参数可能有实际含义（如 ?at_format=one/two）
_SITE_TRACKING = {
    'bbc.com': _BBC_AT,
    'bbc.co.uk': _BBC_AT,
    'twitter.com': {'ref_src', 'ref_url', 's', 't'},
    'x.com': {'ref_src', 'ref_url', 's', 't'},
    'youtube.com': {'si', 'feature'},
    'youtu.be': {'si', 'feature'},
    'bilibili.com': {'spm_id_from', 'vd_source', 'share_source', 'share_medium', 'share_from', 'share_plat',
                     'share_session_id', 'share_tag', 'timestamp', 'unique_k', 'from_spmid'},
    'b23.tv': {'share_source', 'share_medium', 'share_from'},
    'taobao.com': {'spm'},
    'tmall.com': {'spm'},
}
def _site_rule(host):
    for site, rule in _SITE_TRACKING.items():
        if host == site or host.endswith('.' + site):
            return rule
    return None


def _site_drops(rule, key):
    if rule is None:
        return False
    if isinstance(rule, re.Pattern):
        return bool(rule.match(key))
    return key.lower() in rule


def norm_url(url):
    """同链接判定用的规范化地址；不是 http(s) 返回空串。"""
    raw = str(url or '').strip()
    if not re.match(r'^https?://', raw, re.I):
        return ''
    parts = urlsplit(raw)
    host = parts.netloc.lower()
    if host.startswith('www.'):
        host = host[4:]
    path = parts.path or '/'
    if host == 't.me' and path.startswith('/s/'):
        path = path[2:]
    path = path.rstrip('/') or '/'
    rule = _site_rule(host)
    # 按字节解析查询参数，保留非 UTF-8 百分号字节（如 %FF vs %FE），避免替换字符导致不同链接误判相同
    kept = []
    for kb, vb in parse_qsl(parts.query.encode('utf-8'), keep_blank_values=True):
        try:
            k_str = kb.decode('utf-8')
        except UnicodeDecodeError:
            kept.append((kb, vb))
            continue
        if not _TRACKING.match(k_str) and not _site_drops(rule, k_str):
            kept.append((kb, vb))
    query = sorted(kept, key=lambda kv: kv[0])      # 稳定排序：同名参数保持原相对顺序
    fragment = parts.fragment if parts.fragment[:1] in ('/', '!') else ''
    return urlunsplit(('https', host, path, urlencode(query), fragment))


def norm_title(text):
    """原标题比较用：只去首尾空白、合并连续空白；不改大小写、全半角和标点。"""
    return re.sub(r'\s+', ' ', str(text or '')).strip()


def _when(item):
    try:
        moment = datetime.fromisoformat(str(item.get('published_at')).replace('Z', '+00:00'))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _ref(item):
    ref = {k: item.get(k) for k in ('id', 'source_id', 'source_name', 'title', 'url', 'published_at')}
    tr = item.get('translation') or {}
    if item.get('translated') and tr.get('title'):
        ref['title_zh'] = tr['title']
    return ref


def _has_veto(title):
    text = unicodedata.normalize('NFKC', str(title or '')).strip()
    if not text:
        return True
    if text.endswith(('?', '？')):
        return True
    if any(word in text for word in _VETO_ZH):
        return True
    return bool(_VETO_LIVE_RE.search(text))


def _has_nonempty_zh_summary(item):
    return bool(_ZH_CHAR_RE.search(str(item.get('summary') or '')))


def _adjacent_dates(moment):
    if moment == datetime.min.replace(tzinfo=timezone.utc):
        return frozenset()
    out = set()
    for tz in (timezone.utc, BEIJING):
        day = moment.astimezone(tz).date()
        for delta in (-1, 0, 1):
            cur = day + timedelta(days=delta)
            out.add((cur.month, cur.day))
    return frozenset(out)


def _mask_spaces(text, start, end):
    return text[:start] + (' ' * (end - start)) + text[end:]


def _norm_decimal(raw):
    try:
        value = Decimal(raw.replace(',', ''))
    except InvalidOperation:
        return None
    return value


def _decimal_label(value):
    normalized = value.normalize()
    text = format(normalized, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text or '0'


def _extract_features(text, moment, *, for_spec=False):
    """提取路径 2 特征（含字符区间，供去重叠独立锚点计数）及带单位数值表。"""
    cleaned = unicodedata.normalize('NFKC', str(text or ''))
    spans = {}
    unit_nums = {}
    adjacent = _adjacent_dates(moment)

    # 1. 排除星期词
    for match in _WEEKDAY_RE.finditer(cleaned):
        cleaned = _mask_spaces(cleaned, match.start(), match.end())

    # 2. 提取日期 token，显式排除发布日 ±1 天日期
    for regex in (_DATE_ZH_RE, _DATE_ISO_RE):
        for match in list(regex.finditer(cleaned)):
            month, day = int(match.group(1)), int(match.group(2))
            if 1 <= month <= 12 and 1 <= day <= 31 and (month, day) not in adjacent:
                spans.setdefault(f'date:{month:02d}-{day:02d}', []).append((match.start(), match.end()))
            cleaned = _mask_spaces(cleaned, match.start(), match.end())

    # 3. 提取带单位数字，并记录同量纲数值供冲突否决
    for match in list(_NUM_UNIT_RE.finditer(cleaned)):
        value = _norm_decimal(match.group(1))
        unit = match.group(2)
        if value is not None:
            if unit in _CONFLICT_UNITS:
                dim, scale = _CONFLICT_UNITS[unit]
                scaled = (value * scale).normalize()
                unit_nums.setdefault(dim, set()).add(scaled)
                token = f'num:{_decimal_label(scaled)}{dim}'
            else:
                token = f'num:{_decimal_label(value)}{unit}'
            spans.setdefault(token, []).append((match.start(), match.end()))
        cleaned = _mask_spaces(cleaned, match.start(), match.end())

    # 4. 英文 / 字母数字词
    for match in _EN_TOKEN_RE.finditer(cleaned):
        token = match.group(0).lower().strip('._-')
        if len(token) >= 2 and token not in _EN_STOP:
            spans.setdefault(f'en:{token}', []).append((match.start(), match.end()))

    # 5. 无单位数字：显式排除 <=3 位纯小整数
    for match in _BARE_NUM_RE.finditer(cleaned):
        raw = match.group(1).replace(',', '')
        if '.' in raw:
            value = _norm_decimal(raw)
            if value is not None:
                spans.setdefault(f'num:{_decimal_label(value)}', []).append((match.start(), match.end()))
        elif len(raw) > 3:
            spans.setdefault(f'num:{raw}', []).append((match.start(), match.end()))

    # 6. 去虚词中文 2-gram（按虚词切段，保留原始字符区间）
    start = None
    for idx, ch in enumerate(cleaned):
        if '\u4e00' <= ch <= '\u9fff' and ch not in _ZH_SPLIT_CHARS:
            if start is None:
                start = idx
        else:
            if start is not None and idx - start >= 2:
                for pos in range(start, idx - 1):
                    bigram = cleaned[pos:pos + 2]
                    if not (for_spec and bigram in _ZH_STOP_BIGRAMS):
                        spans.setdefault(f'zh:{bigram}', []).append((pos, pos + 2))
            start = None
    if start is not None and len(cleaned) - start >= 2:
        for pos in range(start, len(cleaned) - 1):
            bigram = cleaned[pos:pos + 2]
            if not (for_spec and bigram in _ZH_STOP_BIGRAMS):
                spans.setdefault(f'zh:{bigram}', []).append((pos, pos + 2))

    return spans, unit_nums


def _count_independent_runs(spans_map, tokens):
    """统计共享特征在标题中占据的互不重叠连续片段数，防止单个长专名拆成多个相邻 2-gram 虚增锚点。"""
    intervals = []
    for token in tokens:
        intervals.extend(spans_map.get(token, ()))
    if not intervals:
        return 0
    intervals.sort()
    runs = 1
    cur_end = intervals[0][1]
    for start, end in intervals[1:]:
        if start <= cur_end:
            if end > cur_end:
                cur_end = end
        else:
            runs += 1
            cur_end = end
    return runs


def _has_numeric_conflict(left_units, right_units):
    for dim in left_units.keys() & right_units.keys():
        if not (left_units[dim] & right_units[dim]):
            return True
    return False


def _jaccard(left, right):
    if not left or not right:
        return 0.0
    inter = len(left & right)
    return inter / (len(left) + len(right) - inter)


def _pick_primary(members, *, used_path2, preferred_set):
    if len(members) <= 1:
        return members[0]
    if not used_path2:
        return next((m for m in members if m.get('highlight') or m.get('fold_preferred')), members[0])
    return min(
        members,
        key=lambda m: (
            0 if m.get('id') in preferred_set else 1,
            0 if m.get('fold_preferred') else 1,
            0 if _has_nonempty_zh_summary(m) else 1,
            _when(m),
            str(m.get('id')),
        ),
    )


def cluster(items, *, title_key=lambda item: item.get('title'), channel=None, preferred=None):
    """items：同一频道的条目。返回 [[主条, 折叠条…], …]，组按主条发布时间倒序，组内折叠条按时间正序。不改入参。
    结果只取决于条目本身，与输入顺序无关。"""
    order = sorted(items, key=lambda i: (_when(i), str(i.get('id')), str(i.get('source_id')), str(i.get('url'))))
    count = len(order)
    if not count:
        return []
    use_event_fold = channel in EVENT_FOLD_CHANNELS
    preferred_set = frozenset(preferred) if preferred else frozenset()

    times = [_when(it) for it in order]
    urls = [norm_url(it.get('url')) for it in order]
    raw_titles = [norm_title(title_key(it)) for it in order]

    vetos = [False] * count
    title_spans = [None] * count
    unit_maps = [None] * count
    full_keys = [None] * count
    specs = [frozenset()] * count

    if use_event_fold:
        for idx, it in enumerate(order):
            pub_title = it.get('title') or ''
            pub_summary = str(it.get('summary') or '')[:EVENT_SUMMARY_CHARS]
            vetos[idx] = _has_veto(pub_title)
            spans, units = _extract_features(pub_title, times[idx], for_spec=True)
            full_spans, _ = _extract_features(f'{pub_title} {pub_summary}', times[idx], for_spec=False)
            title_spans[idx] = spans
            unit_maps[idx] = units
            full_keys[idx] = frozenset(full_spans)

        # 与输入顺序 100% 无关的 ±24h 邻域文档频率过滤：DF >= max(5, ceil(N * 0.15))
        for idx in range(count):
            moment = times[idx]
            neighbors = [j for j in range(count) if abs(times[j] - moment) <= WINDOW]
            df_limit = max(5, math.ceil(len(neighbors) * 0.15))
            df_counts = Counter(tok for j in neighbors for tok in title_spans[j])
            specs[idx] = frozenset(tok for tok in title_spans[idx] if df_counts[tok] < df_limit)

    def pair_match(a_idx, b_idx):
        if urls[a_idx] and urls[a_idx] == urls[b_idx] and raw_titles[a_idx] and raw_titles[a_idx] == raw_titles[b_idx]:
            return 'path1'
        if not use_event_fold:
            return None
        # 同规范链接但原标题不同由路径 1 兜底拒折（防滚动直播页或共享模板译文误折）
        if urls[a_idx] and urls[a_idx] == urls[b_idx]:
            return None
        if vetos[a_idx] or vetos[b_idx]:
            return None
        if _has_numeric_conflict(unit_maps[a_idx], unit_maps[b_idx]):
            return None
        shared = specs[a_idx] & specs[b_idx]
        if len(shared) < EVENT_MIN_SHARED_SPEC:
            return None
        indep = min(
            _count_independent_runs(title_spans[a_idx], shared),
            _count_independent_runs(title_spans[b_idx], shared),
        )
        if indep < EVENT_MIN_SHARED_SPEC:
            return None
        if _jaccard(full_keys[a_idx], full_keys[b_idx]) < EVENT_JACCARD_THRESHOLD:
            return None
        return 'path2'

    # 单遍确定性全连接贪心聚类（不做传递闭包、不做事后合并）
    groups = []  # [([member_idx, ...], used_path2), ...]
    for idx in range(count):
        src = order[idx].get('source_id')
        for g_idx, (members, used_path2) in enumerate(groups):
            if any(order[m].get('source_id') == src for m in members):
                continue
            if times[idx] - times[members[0]] > WINDOW:
                continue
            kinds = []
            matched_all = True
            for m in members:
                kind = pair_match(m, idx)
                if kind is None:
                    matched_all = False
                    break
                kinds.append(kind)
            if not matched_all:
                continue
            will_use_path2 = used_path2 or ('path2' in kinds)
            if will_use_path2 and (vetos[idx] or any(vetos[m] for m in members)):
                continue
            members.append(idx)
            if will_use_path2 and not used_path2:
                groups[g_idx] = (members, True)
            break
        else:
            groups.append(([idx], False))

    out = []
    for member_idxs, used_path2 in groups:
        members = [order[m] for m in member_idxs]
        primary = _pick_primary(members, used_path2=used_path2, preferred_set=preferred_set)
        out.append([primary] + [m for m in members if m is not primary])
    out.sort(key=lambda g: (_when(g[0]), str(g[0].get('id'))), reverse=True)
    return out


def fold(items, *, title_key=lambda item: item.get('title'), channel=None, preferred=None):
    """返回 (频道里显示的主条列表（带 merged[] 的浅拷贝）, 被折叠的完整条目列表)。没有重复时原样返回。"""
    shown, folded = [], []
    for group in cluster(items, title_key=title_key, channel=channel, preferred=preferred):
        primary, rest = group[0], group[1:]
        if rest:
            primary = dict(primary, merged=[_ref(m) for m in rest])
            folded.extend(rest)
        shown.append(primary)
    return shown, folded

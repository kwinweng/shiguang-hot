"""统一条目 / 热搜 / 博主卡片的校验。只用标准库，返回错误列表，不抛异常（除 ContractError 便捷包装）。"""
import json
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import parse_qs, quote, urljoin, urlsplit, urlunsplit

from .finance_table import valid_finance_table

HERE = Path(__file__).resolve().parent
ITEMS_SCHEMA = 'rebang.items/1'
HOTSEARCH_SCHEMA = 'rebang.hotsearch/1'
HEALTH_SCHEMA = 'rebang.source-health/1'
KINDS = ('news', 'post')
NEWS_BODY_STATUSES = ('unknown', 'full', 'summary', 'quote', 'media')
PROVIDER_STATUS = ('ok', 'empty', 'error')
MEDIA_TYPES = ('image', 'video', 'gif', 'youtube')   # youtube：url 是 youtube-nocookie 嵌入地址，preview_url 是封面
METRIC_KEYS = ('reply', 'repost', 'like', 'quote', 'bookmark', 'view')
MT_LABEL = '机器翻译'


class ContractError(ValueError):
    pass


_DNS_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', re.I | re.ASCII)
_AUTHORITY = re.compile(r'(?:\[[0-9a-fA-F:.]+\]|[a-zA-Z0-9.-]+)(?::[0-9]+)?')
# RFC 3986: pchar plus slash in paths; query and fragment also allow question marks.
_PCHAR = r"[A-Za-z0-9._~!$&'()*+,;=:@/-]"
_URL_PATH = re.compile(rf'(?:{_PCHAR}|%[0-9A-Fa-f]{{2}})*')
_URL_QUERY_FRAGMENT = re.compile(rf'(?:{_PCHAR}|\?|%[0-9A-Fa-f]{{2}})*')


def _dns_name(host):
    name = host.removesuffix('.')
    labels = name.split('.')
    return (len(name) <= 253 and not labels[-1].isdigit() and all(_DNS_LABEL.fullmatch(label) for label in labels))


def _source_url(url):
    if not isinstance(url, str) or any(c == '\\' or c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        return False
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ('http', 'https') or not _AUTHORITY.fullmatch(parts.netloc) or parts.port == 0):
            return False
        if (not _URL_PATH.fullmatch(parts.path) or not _URL_QUERY_FRAGMENT.fullmatch(parts.query)
                or not _URL_QUERY_FRAGMENT.fullmatch(parts.fragment)):
            return False
        if _dns_name(parts.hostname):
            return True
        ip_address(parts.hostname)
        return True
    except ValueError:
        return False


SOURCE_TYPES = ('feed', 'page')
SOURCE_ADAPTERS = ('rss_atom', 'github_trending', 'html_list', 'sitemap', 'cookbook_registry', 'qwen_api')
DISCOVERY_ADAPTERS = frozenset(('html_list', 'sitemap', 'cookbook_registry'))
SELF_BODIED_ADAPTERS = frozenset(('qwen_api',))
BLOCKS_CAPABLE_ADAPTERS = frozenset(('rss_atom', *SELF_BODIED_ADAPTERS))
SOURCE_GROUPS = ('oss-tools', 'official-blog', 'cookbook')
LANG_HINTS = ('zh',)
FALLBACK_DATE_MODES = ('article_meta_or_first_seen', 'first_seen')
DEFAULT_PAGE1_SOURCE_CAP = 6
DEFAULT_CURATED_WINDOW_DAYS = 14
CHANNEL_KEYS = frozenset((
    'slug',
    'name',
    'order',
    'sources',
    'note',
    'hotsearch',
    'page1_source_cap',
    'curated_window_days',
))
SOURCE_KEYS = frozenset((
    'id',
    'name',
    'type',
    'url',
    'stability',
    'enabled',
    'adapter',
    'adapter_config',
    'lang_hint',
    'source_group',
    'article_hosts',
    'note',
    'curated',
))
ADAPTER_CONFIG_KEYS = frozenset((
    'use_content_encoded',
    'fallback_date',
    'require_full',
    'summary_only',
    'since',
    'initial_backfill_limit',
    'max_items_per_run',
    'url_pattern',
    'exclude_pattern',
    'link_selector',
    'base_url',
    'registry_url',
    'render_url_template',
    'provides_blocks',
))
_ISO_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_TEMPLATE_TOKEN = re.compile(r'\{([^{}]+)\}')
_COOKBOOK_TEMPLATE_TOKENS = frozenset(('path', 'path_no_ext', 'path_slug', 'slug'))
_ALLOWED_COOKBOOK_REGISTRY_HOSTS = frozenset(('raw.githubusercontent.com',))
_ALLOWED_QWEN_API_HOSTS = frozenset(('qwen.ai',))


def source_adapter(source):
    """Return the effective adapter name for a channels.json source entry."""
    adapter = source.get('adapter')
    if adapter:
        return adapter
    return 'github_trending' if source.get('type') == 'page' else 'rss_atom'


def _https_source_url(url):
    return _source_url(url) and urlsplit(url).scheme == 'https'


def _pos_int(value, *, max_value=100):
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= max_value


def _validate_adapter_config(sid, adapter, cfg, hosts):
    if not isinstance(cfg, dict):
        raise ContractError(f'{sid}.adapter_config 必须是对象')
    unknown = sorted(set(cfg) - ADAPTER_CONFIG_KEYS)
    if unknown:
        raise ContractError(f'{sid}.adapter_config 包含未定义字段：{unknown}')
    for flag in ('use_content_encoded', 'require_full', 'summary_only', 'provides_blocks'):
        if flag in cfg and not isinstance(cfg[flag], bool):
            raise ContractError(f'{sid}.adapter_config.{flag} 必须是布尔')
    if 'fallback_date' in cfg and cfg['fallback_date'] not in FALLBACK_DATE_MODES:
        raise ContractError(f'{sid}.adapter_config.fallback_date 必须是 {FALLBACK_DATE_MODES}')
    if 'since' in cfg:
        since = cfg['since']
        if not isinstance(since, str) or not _ISO_DATE.fullmatch(since):
            raise ContractError(f'{sid}.adapter_config.since 必须是 YYYY-MM-DD 日期字符串')
        try:
            date.fromisoformat(since)
        except ValueError:
            raise ContractError(f'{sid}.adapter_config.since 不是合法日历日期：{since!r}') from None
    for bound in ('initial_backfill_limit', 'max_items_per_run'):
        if bound in cfg and not _pos_int(cfg[bound]):
            raise ContractError(f'{sid}.adapter_config.{bound} 必须是 1..100 的整数')
    for pat_key in ('url_pattern', 'exclude_pattern'):
        if pat_key in cfg:
            pat = cfg[pat_key]
            if not isinstance(pat, str) or not pat.strip():
                raise ContractError(f'{sid}.adapter_config.{pat_key} 必须是非空正则表达式字符串')
            try:
                re.compile(pat)
            except re.error:
                raise ContractError(f'{sid}.adapter_config.{pat_key} 正则无效') from None
    if 'link_selector' in cfg:
        sel = cfg['link_selector']
        if not isinstance(sel, str) or not sel.strip():
            raise ContractError(f'{sid}.adapter_config.link_selector 必须是非空字符串')
    for url_key in ('base_url', 'registry_url'):
        if url_key in cfg and not _https_source_url(cfg[url_key]):
            raise ContractError(f'{sid}.adapter_config.{url_key} 必须是有效 HTTPS 地址')
    if 'render_url_template' in cfg:
        tmpl = cfg['render_url_template']
        if not isinstance(tmpl, str) or not tmpl.startswith('https://') or any(c.isspace() for c in tmpl):
            raise ContractError(f'{sid}.adapter_config.render_url_template 必须是 HTTPS URL 模板')
        tokens = _TEMPLATE_TOKEN.findall(tmpl)
        if not tokens or any(tok not in _COOKBOOK_TEMPLATE_TOKENS for tok in tokens):
            raise ContractError(
                f'{sid}.adapter_config.render_url_template 仅允许占位符 {sorted(_COOKBOOK_TEMPLATE_TOKENS)}'
            )
        sample_url = _TEMPLATE_TOKEN.sub('sample', tmpl)
        if not _https_source_url(sample_url):
            raise ContractError(f'{sid}.adapter_config.render_url_template 不是合法 HTTPS 模板')
        tmpl_host = (urlsplit(sample_url).hostname or '').lower().removesuffix('.').removeprefix('www.')
        if hosts:
            allowed_keys = {h.lower().removesuffix('.').removeprefix('www.') for h in hosts}
            if tmpl_host not in allowed_keys:
                raise ContractError(f'{sid}.adapter_config.render_url_template 域名必须命中 article_hosts 白名单')
    if cfg.get('provides_blocks') is True and adapter not in BLOCKS_CAPABLE_ADAPTERS:
        raise ContractError(f'{sid}.adapter_config 冲突：适配器 {adapter} 不支持 provides_blocks=true')
    provides_blocks = bool(cfg.get('provides_blocks')) or adapter in SELF_BODIED_ADAPTERS
    if provides_blocks and cfg.get('require_full') is True:
        raise ContractError(f'{sid}.adapter_config 冲突：自带正文适配器禁止同时配置 require_full=true')
    if cfg.get('summary_only') is True and cfg.get('require_full') is True:
        raise ContractError(f'{sid}.adapter_config 冲突：summary_only=true 与 require_full=true 互斥')
    if cfg.get('summary_only') is True and provides_blocks:
        raise ContractError(f'{sid}.adapter_config 冲突：summary_only=true 与 provides_blocks=true 互斥')
    if adapter == 'cookbook_registry' and not cfg.get('render_url_template'):
        raise ContractError(f'{sid}.adapter_config 缺少 cookbook_registry 必需的 render_url_template')


def _source_host_scope(source):
    """Return an explicit path-level scope token for a source, or None when unscoped."""
    cfg = source.get('adapter_config')
    if not isinstance(cfg, dict):
        return None
    if isinstance(cfg.get('render_url_template'), str) and cfg['render_url_template'].strip():
        return ('template', cfg['render_url_template'].strip())
    if isinstance(cfg.get('url_pattern'), str) and cfg['url_pattern'].strip():
        return ('pattern', cfg['url_pattern'].strip())
    return None


def _validate_source_list(config):
    ids, domains = {}, {}

    def register(seen, key, label, field):
        if key in seen:
            raise ContractError(f'{field} 重复：{label} 与 {seen[key]}（{key}）')
        seen[key] = label

    def register_host(key, label, scope):
        existing = domains.get(key)
        if existing is None:
            domains[key] = [(label, scope)]
            return
        if scope is None:
            raise ContractError(f'article_hosts 媒体域名 重复：{label} 与 {existing[0][0]}（{key}）')
        for prev_label, prev_scope in existing:
            if prev_scope is None or prev_scope == scope:
                raise ContractError(f'article_hosts 媒体域名 重复：{label} 与 {prev_label}（{key}）')
        existing.append((label, scope))

    def source_id(value, field):
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', value):
            raise ContractError(f'{field} 无效：{value!r}')
        register(ids, value.lower(), f'{field}={value}', '来源 ID')

    excluded = config.get('excluded_sources', [])
    if not isinstance(excluded, list):
        raise ContractError('excluded_sources 必须为来源 ID 列表')
    for index, value in enumerate(excluded):
        source_id(value, f'excluded_sources[{index}]')
    for ch_index, channel in enumerate(config['channels']):
        if not isinstance(channel, dict):
            raise ContractError(f'channels[{ch_index}] 必须是对象')
        ch_label = channel.get('slug') or f'#{ch_index}'
        unknown_ch = sorted(set(channel) - CHANNEL_KEYS)
        if unknown_ch:
            raise ContractError(f'channels[{ch_label}] 包含未定义字段：{unknown_ch}')
        if 'page1_source_cap' in channel and not _pos_int(channel['page1_source_cap'], max_value=30):
            raise ContractError(f'channels[{ch_label}].page1_source_cap 必须是 1..30 的整数')
        if 'curated_window_days' in channel and not _pos_int(channel['curated_window_days'], max_value=30):
            raise ContractError(f'channels[{ch_label}].curated_window_days 必须是 1..30 的整数')
        for source in channel['sources']:
            if not isinstance(source, dict):
                raise ContractError(f'channels[{ch_label}].sources 项必须是对象')
            sid = source.get('id')
            source_id(sid, 'channels.sources.id')
            unknown_src = sorted(set(source) - SOURCE_KEYS)
            if unknown_src:
                raise ContractError(f'{sid} 包含未定义字段：{unknown_src}')
            if 'enabled' in source and not isinstance(source['enabled'], bool):
                raise ContractError(f'{sid}.enabled 必须是布尔')
            if 'curated' in source and not isinstance(source['curated'], bool):
                raise ContractError(f'{sid}.curated 必须是布尔')
            if 'type' in source and source['type'] not in SOURCE_TYPES:
                raise ContractError(f'{sid}.type 无效：只允许 {SOURCE_TYPES}')
            if 'adapter' in source and source['adapter'] not in SOURCE_ADAPTERS:
                raise ContractError(f'{sid}.adapter 无效：只允许 {SOURCE_ADAPTERS}')
            if 'source_group' in source and source['source_group'] not in SOURCE_GROUPS:
                raise ContractError(f'{sid}.source_group 无效：只允许 {SOURCE_GROUPS}')
            if 'lang_hint' in source and source['lang_hint'] not in LANG_HINTS:
                raise ContractError(f'{sid}.lang_hint 无效：一期仅允许 {LANG_HINTS}')
            if ('url' in source or source.get('type') in SOURCE_TYPES) and not _source_url(source.get('url')):
                raise ContractError(f'{sid}.url 无效：应为带有效主机和端口的 HTTP(S) 地址')
            hosts = source.get('article_hosts', [])
            if not isinstance(hosts, list):
                raise ContractError(f'{sid}.article_hosts 必须为媒体域名列表')
            adapter = source_adapter(source)
            if (adapter in DISCOVERY_ADAPTERS or adapter == 'qwen_api') and not hosts:
                raise ContractError(f'{sid}.article_hosts 不能为空：适配器 {adapter} 必须声明域名白名单')
            if 'adapter_config' in source or adapter in ('cookbook_registry', 'qwen_api'):
                _validate_adapter_config(sid, adapter, source.get('adapter_config', {}), hosts)
            if adapter == 'cookbook_registry':
                reg_url = (source.get('adapter_config') or {}).get('registry_url') or source.get('url')
                if not _https_source_url(reg_url):
                    raise ContractError(f'{sid} cookbook_registry 的 registry_url/url 必须是有效 HTTPS 地址')
                reg_host = (urlsplit(reg_url).hostname or '').lower().removesuffix('.').removeprefix('www.')
                if reg_host not in _ALLOWED_COOKBOOK_REGISTRY_HOSTS:
                    raise ContractError(
                        f'{sid} cookbook_registry 的 registry_url 域名仅允许 {sorted(_ALLOWED_COOKBOOK_REGISTRY_HOSTS)}'
                    )
            if adapter == 'qwen_api':
                qwen_url = source.get('url')
                if not _https_source_url(qwen_url):
                    raise ContractError(f'{sid} qwen_api 的 url 必须是有效 HTTPS 地址')
                qwen_parts = urlsplit(qwen_url)
                qwen_host = (qwen_parts.hostname or '').lower().removesuffix('.').removeprefix('www.')
                if qwen_host not in _ALLOWED_QWEN_API_HOSTS:
                    raise ContractError(
                        f'{sid} qwen_api 的 url 域名仅允许 {sorted(_ALLOWED_QWEN_API_HOSTS)}'
                    )
                if parse_qs(qwen_parts.query, keep_blank_values=True).get('language') != ['zh-CN']:
                    raise ContractError(f'{sid} qwen_api 的 url 必须固定 language=zh-CN')
                host_keys = {
                    h.lower().removesuffix('.').removeprefix('www.')
                    for h in hosts if isinstance(h, str)
                }
                if 'qwen.ai' not in host_keys:
                    raise ContractError(f'{sid} qwen_api 的 article_hosts 必须包含 qwen.ai')
            scope = _source_host_scope(source)
            source_domains = {}
            for host in hosts:
                if not isinstance(host, str) or not _dns_name(host) or '.' not in host.removesuffix('.'):
                    raise ContractError(f'{sid}.article_hosts 无效域名：{host!r}')
                key = host.lower().removesuffix('.').removeprefix('www.')
                register(source_domains, key, f'{sid}={host}', 'article_hosts 媒体域名')
                register_host(key, f'{sid}={host}', scope)


def require_full_source_ids(config=None):
    """返回所有已启用且配置了 adapter_config.require_full=true 的来源 ID 集合。"""
    cfg = load_channels() if config is None else config
    return {
        source['id']
        for channel in cfg['channels']
        for source in channel['sources']
        if source.get('enabled', True) and (source.get('adapter_config') or {}).get('require_full') is True
    }


def summary_only_source_ids(config=None):
    """返回所有已启用且配置了 adapter_config.summary_only=true 的来源 ID 白名单集合（D4）。"""
    cfg = load_channels() if config is None else config
    return frozenset(
        source['id']
        for channel in cfg['channels']
        for source in channel['sources']
        if source.get('enabled', True) and (source.get('adapter_config') or {}).get('summary_only') is True
    )


def zh_hint_source_ids(config=None):
    """返回所有已启用且显式声明 lang_hint='zh' 的原生中文技术官博白名单集合（D1）。"""
    cfg = load_channels() if config is None else config
    return frozenset(
        source['id']
        for channel in cfg['channels']
        for source in channel['sources']
        if source.get('enabled', True) and source.get('lang_hint') == 'zh'
    )


@lru_cache(maxsize=None)
def _load(name):
    config = json.loads((HERE / f'{name}.json').read_text(encoding='utf-8'))
    if name == 'channels':
        _validate_source_list(config)
    if name == 'bloggers':
        _prepare_bloggers(config)
    return config


def _prepare_bloggers(config):
    """没核实过显示名的账号只写 handle：显示名回退为 handle 本身，不编名字。"""
    for platform in config['platforms']:
        for account in platform['accounts']:
            account.setdefault('name', account['handle'])


def load_channels():
    return _load('channels')


def load_hotsearch():
    return _load('hotsearch')


def load_bloggers():
    return _load('bloggers')


def telegram_accounts():
    """返回 bloggers.json 中电报（telegram）平台配置的全部频道账号。"""
    for platform in load_bloggers()['platforms']:
        if platform.get('id') == 'telegram':
            return list(platform.get('accounts') or ())
    return []


# 2026-11-28 环球并入时事：旧数据（旧采集输入、归档）里的 world 当作 current 读，写出一律是新名。
LEGACY_CHANNELS = {'world': 'current'}


def canonical_channel(slug):
    return LEGACY_CHANNELS.get(slug, slug)


def channel_slugs():
    return [c['slug'] for c in sorted(load_channels()['channels'], key=lambda c: c['order'])]


def source_channel(source_id):
    """来源 id → 频道 slug；不在表里返回 None。"""
    for channel in load_channels()['channels']:
        for source in channel['sources']:
            if source['id'] == source_id:
                return channel['slug']
    return None


def _is_url(value, allow_empty=True):
    if value == '' and allow_empty:
        return True
    if not isinstance(value, str):
        return False
    if any(c == '\\' or c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        return False
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False
    return parts.scheme in ('http', 'https') and bool(parts.hostname) and port != 0


def _has_forbidden_url_chars(value):
    """Reject backslashes, ASCII control chars, and non-Zs whitespace (CR/LF/TAB/NEL/ZL/ZP)."""
    return any(
        c == '\\' or ord(c) < 32 or ord(c) == 127
        or (c.isspace() and unicodedata.category(c) != 'Zs')
        for c in value
    )


def _encode_space_separators(text):
    """Percent-encode Unicode space separators (category Zs, e.g. ASCII space and U+3000)."""
    if not text or not any(c.isspace() for c in text):
        return text
    return ''.join(quote(c, safe='') if unicodedata.category(c) == 'Zs' else c for c in text)


def _is_valid_http_url(value, schemes=('http', 'https')):
    if not _is_url(value, allow_empty=False):
        return False
    return urlsplit(value).scheme in schemes


def sanitize_http_url(url, base='', *, schemes=('http', 'https')):
    """Resolve and sanitize a raw URL into a contract-valid http(s) URL, or '' if invalid.

    - Already contract-valid http(s) URLs are returned unchanged (after .strip() and lowercasing
      only an uppercase HTTP/HTTPS scheme prefix).
    - Unicode space separators (category Zs, e.g. ' ' and U+3000 fullwidth space) inside
      path/query/fragment are percent-encoded (%20, %E3%80%80) so valid internationalized feed
      links (such as DW Chinese RSS slugs) are preserved without relaxing _is_url.
    - Backslashes, control chars (<32, 127), CR/LF/TAB/line-separators, spaces in scheme/host,
      non-http(s) schemes (javascript:, data:, mailto:, ftp:, etc.), malformed relative refs
      (//, ://..., foo:bar), port 0 / invalid ports, and broken IPv6 are rejected -> ''.
    - Relative or protocol-relative URLs are resolved against ``base`` only when ``base`` is
      itself a valid http(s) URL; otherwise ''.
    """
    if not isinstance(url, str):
        return ''
    raw = url.strip()
    if not raw or raw.startswith('#') or _has_forbidden_url_chars(raw):
        return ''
    if raw[:7].lower() == 'http://' or raw[:8].lower() == 'https://':
        scheme_len = 4 if raw[:5].lower() == 'http:' else 5
        if raw[:scheme_len] != raw[:scheme_len].lower():
            raw = raw[:scheme_len].lower() + raw[scheme_len:]
    if _is_valid_http_url(raw, schemes):
        return raw
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ''
    if parts.scheme:
        if parts.scheme not in schemes:
            return ''
        candidate = urlunsplit((
            parts.scheme,
            parts.netloc,
            _encode_space_separators(parts.path),
            _encode_space_separators(parts.query),
            _encode_space_separators(parts.fragment),
        ))
        return candidate if _is_valid_http_url(candidate, schemes) else ''
    if not base:
        return ''
    clean_base = sanitize_http_url(base, '', schemes=('http', 'https'))
    if not clean_base:
        return ''
    if raw.startswith('//'):
        if not parts.hostname:
            return ''
    elif ':' in parts.path.split('/', 1)[0]:
        return ''
    encoded_ref = urlunsplit((
        '',
        parts.netloc,
        _encode_space_separators(parts.path),
        _encode_space_separators(parts.query),
        _encode_space_separators(parts.fragment),
    ))
    try:
        joined = urljoin(clean_base, encoded_ref)
    except ValueError:
        return ''
    return joined if _is_valid_http_url(joined, schemes) else ''


def is_aware_iso(value):
    if not isinstance(value, str):
        return False
    try:
        moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return False
    return moment.tzinfo is not None


def _str(item, key, errors, where, required=True):
    if key not in item:
        if required:
            errors.append(f'{where}: 缺 {key}')
        return
    if not isinstance(item[key], str):
        errors.append(f'{where}: {key} 必须是字符串')


def _image(value, errors, where):
    if value is None:
        return
    if not isinstance(value, dict) or not _is_url(value.get('url'), allow_empty=False):
        errors.append(f'{where}: image 必须是 {{url, width?, height?}} 且 url 为 http(s)')
        return
    for dim in ('width', 'height'):
        if dim in value and not (isinstance(value[dim], int) and value[dim] > 0):
            errors.append(f'{where}: image.{dim} 必须是正整数')


def _is_media_url(value):
    if not _is_url(value, allow_empty=False):
        return False
    parts = urlsplit(value)
    return parts.username is None and parts.password is None


def _blogger(value, errors, where):
    if not isinstance(value, dict):
        errors.append(f'{where}: post 必须带 blogger 对象')
        return
    platforms = {p['id'] for p in load_bloggers()['platforms']}
    if value.get('platform') not in platforms:
        errors.append(f'{where}: blogger.platform 不在 bloggers.json')
    for key in ('handle', 'display_name'):
        _str(value, key, errors, f'{where}.blogger')
    if 'avatar' in value and value['avatar'] is not None and not _is_url(value['avatar'], allow_empty=False):
        errors.append(f'{where}: blogger.avatar 必须是 http(s) 或 null')
    if 'avatar_local' in value and value['avatar_local'] is not None:
        _image_local(value['avatar_local'], errors, f'{where}.blogger')
    if 'bio' in value and value['bio'] is not None and not isinstance(value['bio'], str):
        errors.append(f'{where}: blogger.bio 必须是字符串或 null')
    if 'verified' in value and not isinstance(value['verified'], bool):
        errors.append(f'{where}: blogger.verified 必须是布尔')
    for key, number in (value.get('metrics') or {}).items():
        if key not in METRIC_KEYS or not (isinstance(number, int) and number >= 0):
            errors.append(f'{where}: blogger.metrics.{key} 非法（只认 {METRIC_KEYS}，非负整数；没有就不写）')
    for index, media in enumerate(value.get('media') or []):
        if not isinstance(media, dict) or media.get('type') not in MEDIA_TYPES or not _is_url(media.get('url'), allow_empty=False):
            errors.append(f'{where}: blogger.media[{index}] 需 type∈{MEDIA_TYPES} 与 http(s) url')
    quote = value.get('quote')
    if quote is not None:
        q_media = quote.get('media') if isinstance(quote, dict) else None
        has_q_media = isinstance(q_media, list) and any(
            isinstance(m, dict) and m.get('type') in MEDIA_TYPES and _is_media_url(m.get('url'))
            for m in q_media
        )
        valid_q_text = isinstance(quote, dict) and isinstance(quote.get('text'), str)
        has_q_text = valid_q_text and bool(quote['text'])
        if not (isinstance(quote, dict) and quote.get('handle') and valid_q_text and (has_q_text or has_q_media)):
            errors.append(f'{where}: blogger.quote 只有拿到完整引用（handle + text 或有效 media）才写，否则为 null')
    # quote 允许附带 display_name/avatar/published_at/url/media 等字段，不校验多出来的键
    # forward_chain：可选。微博正文里「回复@某人:」前缀和 //@ 转发链拆出来的纯文本（每段一行），正文只留博主自己的话。
    if 'forward_chain' in value and value['forward_chain'] is not None and not isinstance(value['forward_chain'], str):
        errors.append(f'{where}: blogger.forward_chain 必须是字符串或 null')
    if 'reply_to' in value:
        reply = value['reply_to']
        if not (isinstance(reply, dict) and isinstance(reply.get('handle'), str) and _X_HANDLE.fullmatch(reply['handle'])):
            errors.append(f'{where}: blogger.reply_to 可选；带的话必须是对象且 handle 合法（[A-Za-z0-9_]{{1,15}}），没有就不写')
        else:
            if 'text' in reply and not isinstance(reply['text'], str):
                errors.append(f'{where}: blogger.reply_to.text 必须是字符串')
            if 'url' in reply and not _is_url(reply['url'], allow_empty=False):
                errors.append(f'{where}: blogger.reply_to.url 必须是 http(s)')
    comments = value.get('comments')
    if comments is not None:
        if not isinstance(comments, list):
            errors.append(f'{where}: blogger.comments 必须是数组')
        else:
            for index, comment in enumerate(comments):
                if not (isinstance(comment, dict) and isinstance(comment.get('text'), str) and comment.get('handle')):
                    errors.append(f'{where}: blogger.comments[{index}] 需 handle + text')


def _image_local(value, errors, where):
    """ingest 的本地图：{path, rel?, width?, height?, alt?}。站点构建时复制进 site/media/，改写成相对地址 image.url。"""
    if value is None:
        return
    if not isinstance(value, dict) or not isinstance(value.get('path'), str) or not value['path']:
        errors.append(f'{where}: image_local 必须是 {{path, rel?, width?, height?, alt?}}')
        return
    rel = value.get('rel')
    if rel is not None and (not isinstance(rel, str) or rel.startswith('/') or '..' in rel.split('/')):
        errors.append(f'{where}: image_local.rel 必须是不含 .. 的相对路径')
    for dim in ('width', 'height'):
        if dim in value and not (isinstance(value[dim], int) and value[dim] > 0):
            errors.append(f'{where}: image_local.{dim} 必须是正整数')


QUOTE_KINDS = ('reply', 'forward')
_X_HANDLE = re.compile(r'[A-Za-z0-9_]{1,15}')
BLOCK_TYPES = ('p', 'h', 'quote', 'ul', 'ol', 'img', 'pre', 'hr')


def _nonneg_int(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _news_quote(value, errors, where):
    """TG 引用（回复）/转发：{kind, source_name, url, text}。只写页面上真有的原帖。"""
    if value is None:
        return
    if not isinstance(value, dict) or value.get('kind') not in QUOTE_KINDS or not isinstance(value.get('text'), str) \
            or not isinstance(value.get('source_name'), str) or not _is_url(value.get('url', '')):
        errors.append(f'{where}: quote 必须是 {{kind∈{QUOTE_KINDS}, source_name, url(http(s)/空), text}}')


def _tg(value, errors, where):
    """TG 公开页面上的互动：views(+views_label)、reactions[{emoji,count,label}]、comments_total、comments[{display_name,text}]。"""
    if value is None:
        return
    if not isinstance(value, dict):
        errors.append(f'{where}: tg 必须是对象')
        return
    if 'media' in value:
        media = value['media']
        if not isinstance(media, list):
            errors.append(f'{where}: tg.media 必须是数组')
        else:
            for i, m in enumerate(media):
                if not (isinstance(m, dict) and m.get('type') in ('image', 'video')
                        and _is_url(m.get('url'), allow_empty=False)
                        and _is_url(m.get('preview_url', ''))):
                    errors.append(f'{where}: tg.media[{i}] 必须是带 http(s) 地址的图片或视频')
    if 'video_unavailable' in value and not isinstance(value['video_unavailable'], bool):
        errors.append(f'{where}: tg.video_unavailable 必须是布尔')
    if 'views' in value and not _nonneg_int(value['views']):
        errors.append(f'{where}: tg.views 必须是非负整数')
    for i, r in enumerate(value.get('reactions') or []):
        if not (isinstance(r, dict) and isinstance(r.get('emoji'), str) and r['emoji'] and _nonneg_int(r.get('count'))):
            errors.append(f'{where}: tg.reactions[{i}] 需 emoji + 非负整数 count')
    if 'comments_total' in value and not _nonneg_int(value['comments_total']):
        errors.append(f'{where}: tg.comments_total 必须是非负整数')
    for i, c in enumerate(value.get('comments') or []):
        if not (isinstance(c, dict) and isinstance(c.get('display_name'), str) and isinstance(c.get('text'), str) and c['text']):
            errors.append(f'{where}: tg.comments[{i}] 需 display_name + text')


def _blocks(value, errors, where):
    """按原文顺序的正文块（公众号/博客）：p/h/quote/pre 带 text；ul/ol 带 items；img 带 http(s) src；hr 无内容。"""
    if value is None:
        return
    if not isinstance(value, list):
        errors.append(f'{where}: blocks 必须是数组')
        return
    for i, b in enumerate(value):
        t = b.get('type') if isinstance(b, dict) else None
        ok = t in BLOCK_TYPES
        if ok and t in ('p', 'h', 'quote', 'pre'):
            ok = isinstance(b.get('text'), str) and bool(b['text'].strip())
        elif ok and t in ('ul', 'ol'):
            ok = isinstance(b.get('items'), list) and all(isinstance(x, str) for x in b['items']) and bool(b['items'])
        elif ok and t == 'img':
            ok = _is_url(b.get('src', ''), allow_empty=False)
        if ok and 'table' in b:
            ok = valid_finance_table(b)
        if not ok:
            errors.append(f'{where}: blocks[{i}] 不合格（type∈{BLOCK_TYPES}）')


def valid_body_blocks(value):
    """Validate optional translated layouts without rejecting the incoming source item."""
    errors = []
    _blocks(value, errors, 'translation')
    return not errors


def news_body_status(item):
    """Read a validated news item; legacy items need no on-disk migration."""
    return item.get('body_status', 'unknown')


def validate_item(item, where='item'):
    errors = []
    if not isinstance(item, dict):
        return [f'{where}: 必须是对象']
    for key in ('id', 'kind', 'source_id', 'source_name', 'title', 'summary', 'url', 'published_at', 'lang'):
        _str(item, key, errors, where)
    if errors:
        return errors
    kind = item['kind']
    if kind not in KINDS:
        errors.append(f'{where}: kind 必须是 {KINDS}')
    if not item['id'].startswith(item['source_id'] + ':'):
        errors.append(f'{where}: id 必须是 "<source_id>:<native_id>"')
    if not _is_url(item['url']):
        errors.append(f'{where}: url 只允许 http(s) 或空串')
    if not is_aware_iso(item['published_at']):
        errors.append(f'{where}: published_at 必须是带时区的 ISO 8601')
    if 'fetched_at' in item and not is_aware_iso(item['fetched_at']):
        errors.append(f'{where}: fetched_at 必须是带时区的 ISO 8601')
    if kind == 'news':
        if item.get('channel') not in channel_slugs():
            errors.append(f'{where}: news 的 channel 必须是 {channel_slugs()}')
        else:
            expected = source_channel(item['source_id'])
            highlight_src = load_channels()['highlights']['source_id']
            if expected is None and item['source_id'] != highlight_src:
                errors.append(f'{where}: source_id {item["source_id"]} 不在 channels.json')
            elif expected is not None and expected != item['channel']:
                errors.append(f'{where}: {item["source_id"]} 只能进 {expected}，不能进 {item["channel"]}')
        if not item['title'].strip():
            errors.append(f'{where}: news 必须有标题')
        if 'blogger' in item:
            errors.append(f'{where}: news 不能带 blogger')
        if news_body_status(item) not in NEWS_BODY_STATUSES:
            errors.append(f'{where}: body_status 必须是 {NEWS_BODY_STATUSES}')
    if kind == 'post':
        if item.get('channel') is not None:
            errors.append(f'{where}: 博主帖子不进资讯频道，channel 必须为 null 或不写')
        _blogger(item.get('blogger'), errors, where)
    _news_quote(item.get('quote'), errors, where)
    _tg(item.get('tg'), errors, where)
    _blocks(item.get('blocks'), errors, where)
    _image(item.get('image'), errors, where)
    _image_local(item.get('image_local'), errors, where)
    translated = item.get('translated', False)
    if not isinstance(translated, bool):
        errors.append(f'{where}: translated 必须是布尔')
    translation = item.get('translation')
    if translated:
        if item['lang'].startswith('zh'):
            errors.append(f'{where}: 中文原文不翻译、不打机器翻译标')
        if not isinstance(translation, dict) or not isinstance(translation.get('title'), str) \
                or not isinstance(translation.get('summary'), str):
            errors.append(f'{where}: translated=true 必须带 translation{{title, summary, body?, engine, label}}')
        elif translation.get('label') != MT_LABEL or not translation.get('engine'):
            errors.append(f'{where}: translation.label 必须是「{MT_LABEL}」且写明 engine')
    elif translation is not None:
        errors.append(f'{where}: 未翻译时 translation 必须为 null 或不写')
    for flag in ('highlight', 'published_at_verified', 'fold_preferred', 'feed_attribution'):
        if flag in item and not isinstance(item[flag], bool):
            errors.append(f'{where}: {flag} 必须是布尔')
    return errors


def validate_items_envelope(envelope):
    if not isinstance(envelope, dict) or envelope.get('schema') != ITEMS_SCHEMA:
        return [f'envelope: schema 必须是 {ITEMS_SCHEMA}']
    errors = []
    _str(envelope, 'producer', errors, 'envelope')
    if not is_aware_iso(envelope.get('generated_at')):
        errors.append('envelope: generated_at 必须带时区')
    for key in ('sources', 'platforms'):
        rows = envelope.get(key)
        if rows is None:
            continue
        if not isinstance(rows, list) or not all(isinstance(r, dict) and r.get('id') and r.get('status') for r in rows):
            errors.append(f'envelope: {key} 必须是 [{{id, status, ...}}]')
    items = envelope.get('items')
    if not isinstance(items, list):
        return errors + ['envelope: items 必须是数组']
    seen = set()
    for index, item in enumerate(items):
        errors += validate_item(item, f'items[{index}]')
        if isinstance(item, dict):
            if item.get('id') in seen:
                errors.append(f'items[{index}]: id 重复 {item.get("id")}')
            seen.add(item.get('id'))
    return errors


def hotsearch_beijing_time(value):
    """Parse a hotsearch timestamp that can be represented on the archive calendar."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return moment.astimezone(timezone(timedelta(hours=8))) if moment.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _is_public_json(value):
    # Preserve extension fields, but require the same UTF-8 JSON the site writes.
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (ValueError, TypeError, RecursionError):
        return False
    return True


def _hotsearch_provider_errors(provider, where, known, cap):
    if not isinstance(provider, dict):
        return [f'{where}: 必须是对象']
    errors = []
    if not isinstance(provider.get('id'), str) or provider['id'] not in known:
        errors.append(f'{where}: id 不在 hotsearch.json')
    if provider.get('status') not in PROVIDER_STATUS:
        errors.append(f'{where}: status 必须是 {PROVIDER_STATUS}')
    for field in ('name', 'error'):
        if provider.get(field) is not None and not isinstance(provider[field], str):
            errors.append(f'{where}: {field} 必须是字符串')
    items = provider.get('items')
    if not isinstance(items, list):
        errors.append(f'{where}: items 必须是数组')
        return errors
    if provider.get('status') == 'ok' and not items:
        errors.append(f'{where}: status=ok 时 items 不能为空')
    if provider.get('status') != 'ok' and items:
        errors.append(f'{where}: 失败/空时 items 必须为空（不编排名，不留旧榜冒充今天）')
    if len(items) > cap:
        errors.append(f'{where}: 超过 {cap} 条')
    if provider.get('fetched_at') is not None and not is_aware_iso(provider['fetched_at']):
        errors.append(f'{where}: fetched_at 必须带时区')
    for ii, entry in enumerate(items):
        w = f'{where}.items[{ii}]'
        if not isinstance(entry, dict):
            errors.append(f'{w}: 必须是对象')
            continue
        rank = entry.get('rank')
        if isinstance(rank, bool) or not isinstance(rank, int) or rank < 1:
            errors.append(f'{w}: rank 必须是 >= 1 的整数')
        if not isinstance(entry.get('title'), str) or not entry['title'].strip():
            errors.append(f'{w}: 必须有 title')
        for field in ('hot_label', 'summary'):
            if entry.get(field) is not None and not isinstance(entry[field], str):
                errors.append(f'{w}: {field} 必须是字符串')
        if not _is_url(entry.get('url', ''), allow_empty=False):
            errors.append(f'{w}: url 必须是 http(s)')
        if not isinstance(entry.get('pinned', False), bool):
            errors.append(f'{w}: pinned 必须是布尔')
        if 'hot_score' in entry and entry['hot_score'] is not None:
            score = entry['hot_score']
            if isinstance(score, bool) or not isinstance(score, int) or score < 0:
                errors.append(f'{w}: hot_score 必须是非负整数')
        if 'image' in entry and entry['image'] is not None and not _is_url(entry['image'], allow_empty=False):
            errors.append(f'{w}: image 必须是 http(s) 或 null')
    if not errors and not _is_public_json(provider):
        errors.append(f'{where}: 必须是可编码为 UTF-8 的有效 JSON')
    return errors


def check_hotsearch(payload):
    """Return (isolated snapshot or None, diagnostics), without mutating input.

    An invalid envelope cannot be published. An invalid or duplicate provider
    is reported as an error with no rankings; unaffected providers stay intact.
    """
    if not isinstance(payload, dict) or payload.get('schema') != HOTSEARCH_SCHEMA:
        return None, [f'hotsearch: schema 必须是 {HOTSEARCH_SCHEMA}']
    if hotsearch_beijing_time(payload.get('generated_at')) is None:
        return None, ['hotsearch: generated_at 必须带时区且能转换为北京时间']
    providers = payload.get('providers')
    if not isinstance(providers, list):
        return None, ['hotsearch: providers 必须是数组']
    if not _is_public_json({key: value for key, value in payload.items() if key != 'providers'}):
        return None, ['hotsearch: 外层字段必须是可编码为 UTF-8 的有效 JSON']
    config = load_hotsearch()
    known = {p['id']: p['name'] for p in config['providers']}
    cap = config['max_items_per_provider']
    errors, rows = [], {}
    for pi, provider in enumerate(providers):
        where = f'providers[{pi}]'
        pid = provider.get('id') if isinstance(provider, dict) else None
        row_errors = _hotsearch_provider_errors(provider, where, known, cap)
        if isinstance(pid, str) and pid in rows:
            row_errors.append(f'{where}: 重复的 id')
        errors.extend(row_errors)
        if isinstance(pid, str) and pid in known:
            rows[pid] = ({'id': pid, 'name': known[pid], 'status': 'error', 'fetched_at': None,
                          'items': [], 'error': 'invalid_input'} if row_errors else provider)
    return {**payload, 'providers': list(rows.values())}, errors


def validate_hotsearch(payload):
    return check_hotsearch(payload)[1]

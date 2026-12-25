"""博主条目的公共工具：纯文本化、语言判断、时间、条目组装。只用标准库 + bs4。"""
import hashlib
import math
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

BJT = ZoneInfo('Asia/Shanghai')
SUMMARY_CHARS = 200
BODY_CHARS = 20000
MAX_TITLE_CHARS = 120
TITLE_EXTRACT_CHARS = 80
WECHAT_DEDUP_WINDOW = timedelta(hours=24)
QUOTE_REPAIR_SUFFIX = '-x-quote-repair'
_CJK = re.compile(r'[\u3400-\u9fff\uf900-\ufaff]')
_LATIN = re.compile(r'[A-Za-z]')
_ZERO_WIDTH = re.compile(r'[\u200b\u200c\u200d\ufeff]')
_SENTENCE_END = re.compile(r'(?:[。！？!?；;]|\.(?=\s|$))')
_CLAUSE_END = re.compile(r'[，,：:—–\-、]')


def now_bjt():
    return datetime.now(BJT).replace(microsecond=0)


def iso(moment):
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(BJT).replace(microsecond=0).isoformat()


def parse_time(value):
    """ISO 8601 / RFC 822 → 带时区 datetime；解析不了返回 None（不编时间）。"""
    if not value or not isinstance(value, str):
        return None
    value = value.strip()
    try:
        moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        try:
            moment = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def html_to_text(html):
    if not html:
        return ''
    soup = BeautifulSoup(html, 'html.parser')
    for tag in soup(['script', 'style', 'noscript', 'iframe', 'svg', 'form']):
        tag.decompose()
    for br in soup.find_all('br'):
        br.replace_with('\n')
    text = soup.get_text('\n')
    return normalize_text(text)


def normalize_text(text):
    text = (text or '').replace('\r', '').replace('\xa0', ' ')
    lines = [re.sub(r'[ \t]+', ' ', line).strip() for line in text.split('\n')]
    out, blank = [], False
    for line in lines:
        if not line:
            blank = bool(out)
            continue
        if blank:
            out.append('')
        out.append(line)
        blank = False
    return '\n'.join(out).strip()


def clip(text, limit):
    text = text or ''
    if len(text) <= limit:
        return text
    cut = text[:limit].rstrip()
    return cut + '…'


def summary_of(text):
    """卡片 3 行摘要：正文前几行压成一段，截到 SUMMARY_CHARS。没有正文就空串，不编。"""
    flat = re.sub(r'\s+', ' ', text or '').strip()
    return clip(flat, SUMMARY_CHARS)


def detect_lang(*texts):
    """粗判语言：去掉链接后，汉字数 ×4 ≥ 拉丁字母数 视为中文。"""
    sample = re.sub(r'https?://\S+', ' ', ' '.join(t for t in texts if t))[:4000]
    cjk = len(_CJK.findall(sample))
    latin = len(_LATIN.findall(sample))
    if cjk == 0 and latin == 0:
        return 'zh'
    return 'zh' if cjk * 4 >= latin else 'en'


def _safe_http_url(raw, base_url=''):
    """仅接受解析后为无凭据、无空白/控制符/反斜杠、端口合法的 http(s) 地址。"""
    if not isinstance(raw, str):
        return ''
    raw = raw.strip()
    if not raw or any(c == '\\' or c.isspace() or ord(c) < 32 or ord(c) == 127 for c in raw):
        return ''
    try:
        url = urljoin(base_url, raw)
        if any(c == '\\' or c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
            return ''
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return ''
    if (parts.scheme not in ('http', 'https') or not parts.hostname
            or parts.username is not None or parts.password is not None or port == 0):
        return ''
    return url


def html_images(html, base_url='', limit=4):
    """正文里真实出现的图片（http(s)），跳过 1px 追踪图和 data: 图。"""
    if not html:
        return []
    soup = BeautifulSoup(html, 'html.parser')
    out = []
    for img in soup.find_all('img'):
        src = _safe_http_url(img.get('src') or img.get('data-src') or '', base_url)
        if not src:
            continue
        dims = {}
        for key in ('width', 'height'):
            raw = str(img.get(key) or '').strip()
            if raw.isdigit() and int(raw) > 0:
                dims[key] = int(raw)
        if dims.get('width', 99) <= 2 or dims.get('height', 99) <= 2:
            continue
        if src not in [m['url'] for m in out]:
            out.append({'url': src, **dims})
        if len(out) >= limit:
            break
    return out


def html_videos(html, base_url='', limit=9):
    """正文里真实出现的视频（<video>/<source>/poster），严格校验 http(s) 且拒绝凭据与控制符。"""
    if not html:
        return []
    soup = BeautifulSoup(html, 'html.parser')
    out, seen = [], set()
    for video in soup.find_all('video'):
        poster = _safe_http_url(video.get('poster') or '', base_url)
        src = _safe_http_url(video.get('src') or video.get('data-src') or '', base_url)
        if not src:
            for source in video.find_all('source'):
                cand = _safe_http_url(source.get('src') or source.get('data-src') or '', base_url)
                if cand:
                    src = cand
                    break
        if src:
            entry = {'type': 'video', 'url': src}
            if poster:
                entry['preview_url'] = poster
        elif poster:
            entry = {'type': 'video', 'url': poster, 'preview_url': poster}
        else:
            continue
        if entry['url'] not in seen:
            seen.add(entry['url'])
            out.append(entry)
        if len(out) >= limit:
            break
    return out


def native_id(guid, url):
    guid = (guid or '').strip()
    if guid:
        return guid
    return hashlib.sha1((url or '').encode('utf-8')).hexdigest()[:16]


def source_id(platform, handle):
    return f'{platform}-{handle}'


def _translate_fields(translator, item, keys, kinds, lang):
    """先整批，失败再逐项，这样标题不必等正文。返回 ({field: zh}, engine)。"""
    if not keys:
        return {}, None
    texts = [item[k] for k in keys]
    try:
        result = translator.translate_detailed(texts, lang, kinds)
    except TypeError:
        result = translator.translate_detailed(texts, lang)
    if result is not None:
        out, engine = result
        return {k: zh for k, zh in zip(keys, out) if isinstance(zh, str) and zh.strip()}, engine
    mapped, engine = {}, None
    for key, kind in zip(keys, kinds):
        try:
            one = translator.translate_detailed([item[key]], lang, [kind])
        except TypeError:
            one = translator.translate_detailed([item[key]], lang)
        if one and isinstance(one[0][0], str) and one[0][0].strip():
            mapped[key] = one[0][0]
            engine = one[1]
    return mapped, engine


def _same_text(a, b):
    return isinstance(a, str) and isinstance(b, str) and re.sub(r'\s+', '', a) == re.sub(r'\s+', '', b)


def apply_translation(item, translator, fields=('title', 'summary', 'body'), *, pregate=None, source_lang=None):
    """非中文条目入库时翻译。标题和摘要有译文就先写上，不必等正文；失败的字段不编。"""
    item['translated'] = False
    if item['lang'].startswith('zh') or translator is None:
        item.pop('translation_skipped_reason', None)
        return item
    from rebang.translate.pregate import is_chinese_lang, is_translation_disabled, pregate_for_translator
    if is_translation_disabled(translator):
        item.pop('translation_skipped_reason', None)
        return item
    present = [k for k in fields if item.get(k)]
    if not present:
        item.pop('translation_skipped_reason', None)
        return item
    tr_cache = getattr(translator, 'cache', None)
    all_cached = (
        tr_cache is not None
        and all(tr_cache.get(item[k], item['lang']) is not None for k in present)
    )
    if not all_cached and not is_chinese_lang(source_lang):
        owned_pregate = pregate is None
        if pregate is None:
            pregate = pregate_for_translator(translator)
        if pregate.enabled:
            verdict = pregate.evaluate(item, source_lang=source_lang)
            if owned_pregate and pregate.dirty:
                pregate.save()
            if verdict.skip:
                item['translation_skipped_reason'] = verdict.noise_category
                return item
    item.pop('translation_skipped_reason', None)
    derive_summary = 'body' in present and 'summary' in present and item['summary'] == summary_of(item['body'])
    head = [k for k in present if k in ('title', 'summary')]
    # 摘要可由正文截出时仍先试译摘要，保证列表预览不必等长正文
    tail = [k for k in present if k == 'body']
    translation = {'title': '', 'summary': ''}
    mapped, engine = _translate_fields(translator, item, head, head, item['lang'])
    translation.update(mapped)
    body_map, body_engine = _translate_fields(translator, item, tail, ['body'] * len(tail), item['lang'])
    if body_map.get('body'):
        translation['body'] = body_map['body']
        engine = body_engine or engine
        if derive_summary:
            translation['summary'] = summary_of(translation['body'])
    elif 'body' in present:
        translation['body_pending'] = True
    if not any(translation.get(k) for k in ('title', 'summary', 'body')):
        return item
    # 「译文」和原文一字不差（只差空白）：不是翻译，是原文本来就是中文或引擎没翻；不标已翻译
    done = [k for k in ('title', 'summary', 'body') if k in mapped or (k == 'body' and body_map.get('body'))]
    if done and all(_same_text(translation[k], item.get(k)) for k in done):
        return item
    if not translation.get('title'):
        translation['title'] = item.get('title') or ''
    if translation.get('summary') is None:
        translation['summary'] = ''
    translation['engine'] = engine
    translation['label'] = '机器翻译'
    item['translated'] = True
    item['translation'] = translation
    return item


def quote_translation_input(quote):
    """Return (clipped_text, src_lang) when blogger.quote needs translation, else (None, None).

    Shares the exact tri-state gate with chinese_news and uses BODY_CHARS clipping so
    translate_quote() and _backfill_cached_translation() always hit the same cache key.
    An existing text_zh only satisfies the quote when it passes public_text(); otherwise
    the quote remains eligible for bounded repair/resolution.
    """
    if not isinstance(quote, dict):
        return None, None
    raw = quote.get('text')
    if not isinstance(raw, str) or not raw.strip():
        return None, None
    from rebang.chinese_news import public_text, text_gate_state
    existing_zh = quote.get('text_zh')
    if isinstance(existing_zh, str) and existing_zh.strip() and public_text(existing_zh):
        return None, None
    text = clip(raw, BODY_CHARS)
    if text_gate_state(text, strict=True) != 'translate':
        return None, None
    lang = detect_lang(text)
    src_lang = 'mul' if lang.startswith('zh') else lang
    return text, src_lang


def resolve_cached_quote_translation(quote, cache):
    """Read-only lookup for blogger.quote / blogger.reply_to against cache + 1-shot repair slot.

    Returns one of:
      (None, None)                  — quote does not need translation (already valid Chinese / passthrough)
      ('ready', zh_text)            — valid public_text() Chinese translation found in primary or repair slot
      ('retry_exhausted', None)     — primary and 1-shot repair both exist in cache yet fail public_text()
      ('needs_repair', (text, lang))— primary hit failed public_text(); repair slot not yet cached
      ('needs_primary', (text, lang))— no primary hit in cache yet
    """
    if cache is None:
        return None, None
    q_text, q_lang = quote_translation_input(quote)
    if not q_text:
        return None, None
    from rebang.chinese_news import public_text
    primary = cache.get(q_text, q_lang)
    if primary:
        zh = primary['zh'].strip()
        if public_text(zh):
            return 'ready', zh
        repair_lang = f'{q_lang}{QUOTE_REPAIR_SUFFIX}'
        repair = cache.get(q_text, repair_lang)
        if repair:
            r_zh = repair['zh'].strip()
            if public_text(r_zh):
                return 'ready', r_zh
            return 'retry_exhausted', None
        return 'needs_repair', (q_text, repair_lang)
    return 'needs_primary', (q_text, q_lang)


def translate_quote(item, translator):
    """非中文/含未译外文的 blogger.quote 与 blogger.reply_to 摘要译成中文，原文留在 text，译文存 text_zh。
    无需翻译或已是中文不动。回复摘要和引用共用同一道闸门与缓存键。"""
    if translator is None:
        return
    blogger = item.get('blogger') or {}
    for key in ('quote', 'reply_to'):
        _translate_ref(blogger.get(key), translator)


def _translate_ref(quote, translator):
    if getattr(translator, 'engine', None) == 'cache' and getattr(translator, 'cache', None) is not None:
        state, payload = resolve_cached_quote_translation(quote, translator.cache)
        if state == 'ready':
            quote['text_zh'] = payload
            quote.pop('translation_status', None)
        elif state == 'retry_exhausted':
            quote.pop('text_zh', None)
            quote['translation_status'] = 'retry_exhausted'
        elif state in ('needs_primary', 'needs_repair'):
            q_text, q_lang = payload
            translator.cache.want(q_text, q_lang, kind='quote')
        return
    text, src_lang = quote_translation_input(quote)
    if not text:
        return
    try:
        result = translator.translate_detailed([text], src_lang, ['quote'])
    except TypeError:
        result = translator.translate_detailed([text], src_lang)
    if result is None:
        return
    texts, _engine = result
    if texts and isinstance(texts[0], str) and texts[0].strip():
        zh = texts[0].strip()
        quote['text_zh'] = zh
        from rebang.chinese_news import public_text
        if public_text(zh):
            quote.pop('translation_status', None)


def comment_translation_input(comment):
    """Return (clipped_text, src_lang) when a blogger comment needs translation, else (None, None).

    Shares the exact tri-state gate with chinese_news and uses BODY_CHARS clipping so
    translate_comments() and _backfill_cached_translation() always hit the same cache key.
    """
    if not isinstance(comment, dict):
        return None, None
    raw = comment.get('text')
    if not isinstance(raw, str) or not raw.strip() or comment.get('text_zh'):
        return None, None
    text = clip(raw, BODY_CHARS)
    from rebang.chinese_news import text_gate_state
    if text_gate_state(text, strict=True) != 'translate':
        return None, None
    lang = detect_lang(text)
    src_lang = 'mul' if lang.startswith('zh') else lang
    return text, src_lang


def translate_comments(item, translator):
    """需译回复逐条译成中文，原文留在 text，译文放 text_zh。逐条回填，绝不因 1 条未译导致整批已译热评拿不到译文。"""
    if translator is None:
        return
    comments = (item.get('blogger') or {}).get('comments') or []
    for c in comments:
        text, src_lang = comment_translation_input(c)
        if not text:
            continue
        try:
            result = translator.translate_detailed([text], src_lang, ['comment'])
        except TypeError:
            result = translator.translate_detailed([text], src_lang)
        if result is None:
            continue
        texts, _engine = result
        if texts and isinstance(texts[0], str) and texts[0].strip():
            c['text_zh'] = texts[0].strip()


# ---------- 按原文顺序的正文块（公众号 / 博客文章页忠实还原：段落、标题、图片、引用、列表） ----------

_SKIP_TAGS = {'script', 'style', 'noscript', 'iframe', 'svg', 'form', 'button', 'input', 'mp-common-profile',
              'mpprofile', 'mp-common-videosnap', 'video', 'audio'}
_INLINE_TAGS = {'span', 'strong', 'b', 'em', 'i', 'a', 'code', 'sup', 'sub', 'u', 's', 'font', 'mark', 'small',
                'big', 'abbr', 'cite', 'q', 'del', 'ins', 'label', 'time', 'mp-style-type', 'tt', 'var'}
_HEADING = {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
MAX_BLOCKS = 600


_IMG_SINGLE_ATTRS = ('data-src', 'data-actualsrc', 'data-original', 'data-lazy-src')
_IMG_SRCSET_ATTRS = ('data-srcset', 'srcset')
_MAX_SRCSET_CANDIDATES = 16
_MAX_PICTURE_SOURCES = 16
_MAX_SRCSET_WIDTH = 4000
_MAX_URL_LEN = 4096
_ASCII_WS = ' \t\n\f\r'
_WIDTH_DESC_RE = re.compile(r'^\d+w$')
_DENSITY_DESC_RE = re.compile(r'^(?:\d+(?:\.\d+)?|\.\d+)x$')
_BLOCKED_SOURCE_TYPES = frozenset({
    'image/svg+xml',
    'image/x-icon',
    'image/vnd.microsoft.icon',
    'image/ico',
})


_NPR_BRIGHTSPOT_HOST = 'npr.brightspotcdn.com'
_NPR_BRIGHTSPOT_ORIGIN_RE = re.compile(
    r'^(?:media\.npr\.org|npr-(?:brightspot|production-npr)\.s3(?:\.[a-z0-9-]+)?\.amazonaws\.com)$'
)


def unwrap_image_url(src):
    """拆解被拦截/代理的图片中转地址：
    1. Wechat2RSS 的 img-proxy/?u=<原图> 拆回公众号原图地址（Cloudflare 拦截导致手机常打不开）；
    2. NPR 的 npr.brightspotcdn.com/dims{3,4}/.../?url=<原图> 拆回白名单 NPR 源站 HTTPS 地址
       （CloudFront 地区封锁返回 403，直接回源 S3 / media.npr.org 可正常加载）。
    """
    from urllib.parse import parse_qs, urlunsplit
    if not isinstance(src, str) or not src:
        return src
    try:
        parts = urlsplit(src)
    except ValueError:
        return src
    if parts.path.rstrip('/').endswith('img-proxy'):
        inner = (parse_qs(parts.query).get('u') or [''])[0]
        safe_inner = _safe_http_url(inner)
        if safe_inner:
            return safe_inner
    host = (parts.hostname or '').lower()
    if parts.scheme in ('http', 'https') and host == _NPR_BRIGHTSPOT_HOST and parts.path.startswith(('/dims3/', '/dims4/')):
        inner = (parse_qs(parts.query).get('url') or [''])[0]
        safe_inner = _safe_http_url(inner)
        if safe_inner and not _is_svg_or_ico_url(safe_inner):
            inner_parts = urlsplit(safe_inner)
            inner_host = (inner_parts.hostname or '').lower()
            if inner_parts.port is None and _NPR_BRIGHTSPOT_ORIGIN_RE.match(inner_host):
                if inner_parts.scheme == 'http':
                    upgraded = urlunsplit(('https', inner_parts.netloc, inner_parts.path, inner_parts.query, inner_parts.fragment))
                    if _safe_http_url(upgraded):
                        return upgraded
                return safe_inner
    return src


def _is_allowed_picture_source_type(raw_type):
    if raw_type is None:
        return True
    mime = str(raw_type).split(';', 1)[0].strip().lower()
    if not mime:
        return True
    if not mime.startswith('image/'):
        return False
    return mime not in _BLOCKED_SOURCE_TYPES


def _is_svg_or_ico_url(url):
    try:
        path = urlsplit(url).path.lower()
    except ValueError:
        return False
    return path.endswith('.svg') or path.endswith('.ico')


def _iter_srcset_entries(srcset, max_entries=_MAX_SRCSET_CANDIDATES):
    """按 HTML 标准“URL + 空白 + 描述符”解析 srcset，兼容含逗号的 CDN URL（如 Cloudinary）。"""
    if not isinstance(srcset, str) or not srcset:
        return []
    n = len(srcset)
    pos = 0
    entries = []
    while pos < n and len(entries) < max_entries:
        while pos < n and (srcset[pos] in _ASCII_WS or srcset[pos] == ','):
            pos += 1
        if pos >= n:
            break
        start = pos
        while pos < n and srcset[pos] not in _ASCII_WS:
            pos += 1
        raw_url = srcset[start:pos]
        if raw_url.endswith(','):
            raw_url = raw_url.rstrip(',')
            if raw_url:
                entries.append((raw_url, ''))
            continue
        desc_chars = []
        in_parens = False
        while pos < n:
            ch = srcset[pos]
            pos += 1
            if in_parens:
                desc_chars.append(ch)
                if ch == ')':
                    in_parens = False
            elif ch == ',':
                break
            else:
                if ch == '(':
                    in_parens = True
                desc_chars.append(ch)
        descriptor = ''.join(desc_chars).strip(_ASCII_WS)
        entries.append((raw_url, descriptor))
    return entries


def _parse_srcset_descriptor(desc):
    """仅接受合法正整数 w 或正浮点 x 描述符，或无描述符；其余畸形值返回 None。"""
    if not desc:
        return ('bare', 1.0)
    if any(ch in _ASCII_WS or ch.isspace() for ch in desc):
        return None
    if _WIDTH_DESC_RE.match(desc):
        if len(desc) > 10:
            return None
        width = int(desc[:-1])
        return ('w', width) if width > 0 else None
    if _DENSITY_DESC_RE.match(desc):
        if len(desc) > 16:
            return None
        try:
            density = float(desc[:-1])
        except ValueError:
            return None
        return ('x', density) if density > 0 and math.isfinite(density) else None
    return None


def _select_best_w(w_cands):
    """优先取 ≤ _MAX_SRCSET_WIDTH 的最大宽度候选；若全超限，取最小超限者。"""
    under = [item for item in w_cands if item[0] <= _MAX_SRCSET_WIDTH]
    if under:
        return max(under, key=lambda item: item[0])
    return min(w_cands, key=lambda item: item[0])


def _safe_img_url(raw, base_url=''):
    if not isinstance(raw, str):
        return ''
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > _MAX_URL_LEN or cleaned.startswith('#') or '<' in cleaned or '>' in cleaned:
        return ''
    return _safe_http_url(cleaned, base_url)


def _best_srcset_candidate(srcset, base_url='', *, exclude_svg_ico=False):
    w_cands, x_cands, bare_cands = [], [], []
    for raw_url, raw_desc in _iter_srcset_entries(srcset, _MAX_SRCSET_CANDIDATES):
        parsed_desc = _parse_srcset_descriptor(raw_desc)
        if parsed_desc is None:
            continue
        safe = _safe_img_url(raw_url, base_url)
        if not safe:
            continue
        if exclude_svg_ico and _is_svg_or_ico_url(safe):
            continue
        kind, value = parsed_desc
        if kind == 'w':
            w_cands.append((value, safe))
        elif kind == 'x':
            x_cands.append((value, safe))
        else:
            bare_cands.append(safe)
    if w_cands:
        width, url = _select_best_w(w_cands)
        return ('w', width, url)
    if x_cands:
        pool = list(x_cands)
        if len(bare_cands) == 1:
            pool.append((1.0, bare_cands[0]))
        density, url = max(pool, key=lambda item: item[0])
        return ('x', density, url)
    if len(bare_cands) == 1:
        return ('bare', 1.0, bare_cands[0])
    return None


def _picture_source_url(picture, base_url=''):
    """从 <picture> 的合法 <source> 子元素中挑选最佳非 svg/ico 图片地址。"""
    if picture is None:
        return ''
    w_results, x_results, bare_results = [], [], []
    checked = 0
    for source in picture.find_all('source', recursive=False):
        if checked >= _MAX_PICTURE_SOURCES:
            break
        checked += 1
        if not _is_allowed_picture_source_type(source.get('type')):
            continue
        chosen = None
        for attr in _IMG_SRCSET_ATTRS:
            raw = source.get(attr)
            if isinstance(raw, str) and raw.strip():
                chosen = _best_srcset_candidate(raw, base_url, exclude_svg_ico=True)
                if chosen is not None:
                    break
        if chosen is None:
            continue
        kind, value, url = chosen
        if kind == 'w':
            w_results.append((value, url))
        elif kind == 'x':
            x_results.append((value, url))
        else:
            bare_results.append(url)
    if w_results:
        return _select_best_w(w_results)[1]
    if x_results:
        pool = list(x_results)
        if bare_results:
            pool.append((1.0, bare_results[0]))
        return max(pool, key=lambda item: item[0])[1]
    if bare_results:
        return bare_results[0]
    return ''


def _resolve_img_src(img, base_url='', picture=None):
    """按安全优先级解析 <img> 最佳合法 http(s) 地址，保持 data-src 最高优先级。"""
    for attr in _IMG_SINGLE_ATTRS:
        safe = _safe_img_url(img.get(attr), base_url)
        if safe:
            return safe
    for attr in _IMG_SRCSET_ATTRS:
        raw = img.get(attr)
        if isinstance(raw, str) and raw.strip():
            chosen = _best_srcset_candidate(raw, base_url)
            if chosen is not None:
                return chosen[2]
    pic = picture if picture is not None else img.find_parent('picture')
    if pic is not None:
        pic_url = _picture_source_url(pic, base_url)
        if pic_url:
            return pic_url
    return _safe_img_url(img.get('src'), base_url)


def _img_block(img, base_url, picture=None):
    dims = {}
    for key in ('width', 'height'):
        raw = str(img.get(key) or '').strip()
        if raw.isdigit() and int(raw) > 0:
            dims[key] = int(raw)
    if dims.get('width', 99) <= 2 or dims.get('height', 99) <= 2:
        return None      # 1px 追踪图
    src = _resolve_img_src(img, base_url, picture=picture)
    if not src:
        return None
    src = unwrap_image_url(src)
    if not _safe_http_url(src):
        return None
    block = {'type': 'img', 'src': src}
    ratio = img.get('data-ratio')
    w = img.get('data-w')
    if w and str(w).isdigit():
        block['width'] = int(w)
        try:
            block['height'] = max(1, round(int(w) * float(ratio)))
        except (TypeError, ValueError):
            pass
    alt = img.get('alt')
    if isinstance(alt, str) and alt.strip():
        block['alt'] = alt.strip()
    return block


def _picture_block(picture, base_url):
    imgs = [t for t in picture.find_all('img') if not t.find_parent(_SKIP_TAGS)]
    if imgs:
        return _img_block(imgs[0], base_url, picture=picture)
    src = _picture_source_url(picture, base_url)
    if not src:
        return None
    src = unwrap_image_url(src)
    if not _safe_http_url(src):
        return None
    return {'type': 'img', 'src': src}


def _extract_inline_media_blocks(node, base_url):
    out = []
    for tag in node.find_all(['picture', 'img']):
        if tag.find_parent(_SKIP_TAGS):
            continue
        if tag.name == 'picture':
            block = _picture_block(tag, base_url)
        else:
            if tag.find_parent('picture') is not None:
                continue
            block = _img_block(tag, base_url)
        if block:
            out.append(block)
    return out


_BBC_ICHEF_WIDTH_RE = re.compile(
    r'^/(?:ace/(?:standard|branded_news|ws)|news(?:/branded_news)?)/\d+/',
    re.I,
)
_WP_SIZE_SUFFIX_RE = re.compile(r'-\d{2,5}x\d{2,5}(\.[a-z0-9]+)$', re.I)
_THEME_VARIANT_FILE_RE = re.compile(
    r'^(?P<stem>.+?)(?:__|_|-)(?P<mode>light|dark)(?:\.[0-9a-f]{6,16})?(?P<ext>\.[a-z0-9]{2,5})$',
    re.I,
)


def _canonical_img_dedup_key(url):
    """Conservative canonical key for consecutive duplicate image deduplication."""
    if not isinstance(url, str) or not url.strip():
        return ''
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip().lower()
    host = (parts.hostname or '').lower()
    path = re.sub(r'/{2,}', '/', parts.path or '')
    if len(path) > 1 and path.endswith('/'):
        path = path[:-1]
    if host in ('ichef.bbci.co.uk', 'ichef.bbc.co.uk'):
        host = 'ichef.bbci.co.uk'
        path = _BBC_ICHEF_WIDTH_RE.sub('/_/', path)
    path = _WP_SIZE_SUFFIX_RE.sub(r'\1', path)
    path = re.sub(r'-scaled(\.[a-z0-9]+)$', r'\1', path, flags=re.I)
    path = re.sub(r'\.(jpe?g|png)\.webp$', r'.\1', path, flags=re.I)
    return f'{host}{path.lower()}'


def _is_theme_variant_img_pair(url_a, url_b):
    """Return True when two adjacent images are light/dark theme variants of the same asset."""
    try:
        pa, pb = urlsplit((url_a or '').strip()), urlsplit((url_b or '').strip())
    except ValueError:
        return False
    if (pa.hostname or '').lower() != (pb.hostname or '').lower() or not pa.hostname:
        return False
    file_a = (pa.path or '').rsplit('/', 1)[-1]
    file_b = (pb.path or '').rsplit('/', 1)[-1]
    ma = _THEME_VARIANT_FILE_RE.fullmatch(file_a)
    mb = _THEME_VARIANT_FILE_RE.fullmatch(file_b)
    if not ma or not mb:
        return False
    return (
        ma.group('mode').lower() != mb.group('mode').lower()
        and ma.group('stem').lower() == mb.group('stem').lower()
        and ma.group('ext').lower() == mb.group('ext').lower()
    )


def _dedupe_consecutive_img_blocks(blocks):
    """Collapse immediately adjacent duplicate or light/dark-pair img blocks, keeping informative alt."""
    if not blocks:
        return blocks
    out = []
    for block in blocks:
        if (
            out
            and block.get('type') == 'img'
            and out[-1].get('type') == 'img'
            and block.get('src')
            and out[-1].get('src')
        ):
            prev_src = out[-1]['src']
            cur_src = block['src']
            same = (
                prev_src == cur_src
                or _canonical_img_dedup_key(prev_src) == _canonical_img_dedup_key(cur_src)
                or _is_theme_variant_img_pair(prev_src, cur_src)
            )
            if same:
                if not out[-1].get('alt') and block.get('alt'):
                    out[-1] = {**out[-1], 'alt': block['alt']}
                continue
        out.append(block)
    return out


WECHAT_TAIL = ('跳转微信打开', '阅读原文')


def html_blocks(html, base_url='', wechat=False, *, parse_table=None):
    """HTML → [{type:p|h|quote|ul|ol|img|pre|hr, ...}]，严格按文档顺序；一张图只在它原来的位置出现一次。
    wechat=True：去掉 Wechat2RSS 在开头加的「原创 / 作者 / 日期 / 属地」行和它额外插的封面图（原文正文里没有）。"""
    if not html:
        return []
    soup = BeautifulSoup(html, 'html.parser')
    blocks, buf = [], []

    def flush():
        text = normalize_text(''.join(buf))
        buf.clear()
        if text:
            blocks.append({'type': 'p', 'text': text})

    def inline_text(node):
        node = BeautifulSoup(str(node), 'html.parser')
        for br in node.find_all('br'):
            br.replace_with('\n')
        for tag in node(list(_SKIP_TAGS)):
            tag.decompose()
        return normalize_text(node.get_text(''))

    def walk(node):
        for child in node.children:
            name = getattr(child, 'name', None)
            if name is None:
                if type(child).__name__ in ('Comment', 'Doctype', 'Declaration', 'ProcessingInstruction'):
                    continue
                buf.append(str(child))
                continue
            if name in _SKIP_TAGS:
                continue
            if parse_table and name in ('figure', 'table'):
                table = parse_table(child)
                if table:
                    flush()
                    blocks.append(table)
                    continue
            if name == 'br':
                buf.append('\n')
            elif name == 'picture':
                flush()
                block = _picture_block(child, base_url)
                if block:
                    blocks.append(block)
            elif name == 'img':
                flush()
                block = _img_block(child, base_url)
                if block:
                    blocks.append(block)
            elif name in _HEADING:
                flush()
                text = inline_text(child)
                if text:
                    blocks.append({'type': 'h', 'level': int(name[1]), 'text': text})
                blocks.extend(_extract_inline_media_blocks(child, base_url))
            elif name == 'blockquote':
                flush()
                parts = []
                for p in child.find_all(['p', 'section'], recursive=True) or [child]:
                    if p.find(['p', 'section']):
                        continue
                    t = inline_text(p)
                    if t:
                        parts.append(t)
                text = '\n'.join(parts) if parts else inline_text(child)
                if text:
                    blocks.append({'type': 'quote', 'text': text})
                blocks.extend(_extract_inline_media_blocks(child, base_url))
            elif name in ('ul', 'ol'):
                flush()
                items = [inline_text(li) for li in child.find_all('li', recursive=False)]
                items = [t for t in items if t]
                if items:
                    blocks.append({'type': name, 'items': items})
                blocks.extend(_extract_inline_media_blocks(child, base_url))
            elif name == 'pre':
                flush()
                text = child.get_text('').strip('\n')
                if text.strip():
                    blocks.append({'type': 'pre', 'text': text})
            elif name == 'hr':
                flush()
                blocks.append({'type': 'hr'})
            elif name in _INLINE_TAGS:
                walk(child)
            else:            # p / section / div / figure / table …：块级，前后断段
                flush()
                walk(child)
                flush()
    walk(soup)
    flush()
    blocks = _dedupe_consecutive_img_blocks(blocks)
    if wechat:
        # 开头：Wechat2RSS 插入的「原创 作者 日期 属地」行
        while blocks and blocks[0]['type'] == 'p' and len(blocks[0]['text']) <= 60 and (
                blocks[0]['text'].startswith('原创') or re.search(r'\d{4}-\d{2}-\d{2}', blocks[0]['text'])):
            blocks.pop(0)
        # 紧接着的一张图若不是正文图（公众号正文图都带 data-w/rich_pages），是 Wechat2RSS 加的封面
        first_imgs = soup.find_all('img', limit=1)
        if blocks and blocks[0]['type'] == 'img' and first_imgs and not first_imgs[0].get('data-w') \
                and 'rich_pages' not in (first_imgs[0].get('class') or []):
            blocks.pop(0)
        # 结尾：Wechat2RSS 追加的「跳转微信打开」链接（原文正文里没有）
        while blocks and blocks[-1]['type'] == 'p' and blocks[-1]['text'].strip() in WECHAT_TAIL:
            blocks.pop()
    return blocks[:MAX_BLOCKS]


def blocks_text(blocks):
    """正文块 → 纯文本（搜索、翻译、摘要用），图片不进文本。"""
    out = []
    for b in blocks or []:
        if b['type'] in ('p', 'h', 'quote', 'pre'):
            out.append(b['text'])
        elif b['type'] in ('ul', 'ol'):
            out.extend(('• ' if b['type'] == 'ul' else f'{i}. ') + t for i, t in enumerate(b['items'], 1))
    return '\n\n'.join(out)


def extract_short_title(text, *, max_chars=TITLE_EXTRACT_CHARS):
    """Extract a clean headline (<= max_chars) from an overlong title using first line / first sentence."""
    if not isinstance(text, str):
        return ''
    cleaned = text.replace('\r', '').replace('\xa0', ' ')
    first_line = ''
    for raw_line in cleaned.split('\n'):
        line = re.sub(r'[ \t]+', ' ', raw_line).strip()
        if line:
            first_line = line
            break
    if not first_line:
        return ''
    if len(first_line) <= max_chars:
        return first_line
    window = first_line[:max_chars]
    min_sentence = min(8, max_chars // 4)
    for match in _SENTENCE_END.finditer(window):
        end = match.end()
        if end >= min_sentence:
            cand = window[:end].rstrip('；; ').strip()
            if cand:
                return cand
    # Fallback to clause punctuation in the latter half of the window.
    clause_min = max(min_sentence, max_chars // 2)
    last_clause = None
    for match in _CLAUSE_END.finditer(window[:max_chars - 1]):
        if match.start() >= clause_min:
            last_clause = match.start()
    if last_clause is not None:
        return window[:last_clause].rstrip() + '…'
    # Word-boundary fallback for Latin/spaced text; otherwise character clip.
    cut = first_line[:max_chars - 1]
    space = cut.rfind(' ')
    if space >= clause_min:
        cut = cut[:space]
    return cut.rstrip() + '…'


def _compact_ws(text):
    return re.sub(r'\s+', '', _ZERO_WIDTH.sub('', str(text or '')))


def normalize_overlong_title(item, *, max_title_chars=MAX_TITLE_CHARS, target_chars=TITLE_EXTRACT_CHARS):
    """Guard against full-body-in-title posts (e.g. WeChat image-text posts > 120 chars).

    Short titles (<= max_title_chars) are returned untouched (same object). Overlong titles
    extract a <= target_chars headline and preserve the full original text in body/summary/blocks.
    """
    if not isinstance(item, dict) or item.get('kind') != 'post':
        return item
    raw_title = item.get('title')
    title_overlong = isinstance(raw_title, str) and len(raw_title.strip()) > max_title_chars
    tr = item.get('translation') if item.get('translated') is True and isinstance(item.get('translation'), dict) else None
    tr_title = tr.get('title') if tr else None
    tr_overlong = isinstance(tr_title, str) and len(tr_title.strip()) > max_title_chars
    if not title_overlong and not tr_overlong:
        return item

    out = dict(item)
    if title_overlong:
        full_title = normalize_text(raw_title)
        short_title = extract_short_title(full_title, max_chars=target_chars)
        out['title'] = short_title
        norm_full = _compact_ws(full_title)
        old_body = item.get('body') if isinstance(item.get('body'), str) else ''
        norm_body = _compact_ws(old_body)
        if not norm_body or norm_body in norm_full:
            new_body = clip(full_title, BODY_CHARS)
        elif norm_full in norm_body:
            new_body = old_body
        else:
            new_body = clip(f'{full_title}\n\n{old_body.strip()}', BODY_CHARS)
        out['body'] = new_body
        out['summary'] = summary_of(new_body)

        old_blocks = item.get('blocks')
        if isinstance(old_blocks, list) and old_blocks:
            norm_blocks = _compact_ws(blocks_text(old_blocks))
            if norm_full not in norm_blocks:
                title_blocks = [
                    {'type': 'p', 'text': para}
                    for para in (line.strip() for line in full_title.split('\n'))
                    if para
                ]
                out['blocks'] = (title_blocks + list(old_blocks))[:MAX_BLOCKS]

    if tr_overlong:
        full_tr = normalize_text(tr_title)
        new_tr = dict(tr)
        new_tr['title'] = extract_short_title(full_tr, max_chars=target_chars)
        norm_tr = _compact_ws(full_tr)
        old_tr_body = tr.get('body') if isinstance(tr.get('body'), str) else ''
        norm_tr_body = _compact_ws(old_tr_body)
        if not norm_tr_body or norm_tr_body in norm_tr:
            new_tr['body'] = clip(full_tr, BODY_CHARS)
        elif norm_tr not in norm_tr_body:
            new_tr['body'] = clip(f'{full_tr}\n\n{old_tr_body.strip()}', BODY_CHARS)
        new_tr['summary'] = summary_of(new_tr.get('body') or full_tr)
        out['translation'] = new_tr
    elif title_overlong and tr is not None and not tr.get('body') and isinstance(tr_title, str) and tr_title.strip():
        new_tr = dict(tr)
        new_tr['body'] = tr_title.strip()
        if not new_tr.get('summary'):
            new_tr['summary'] = summary_of(new_tr['body'])
        out['translation'] = new_tr
    return out


def _wechat_norm_title(title):
    if not isinstance(title, str):
        return ''
    cleaned = _ZERO_WIDTH.sub('', title).replace('\xa0', ' ').replace('\u3000', ' ')
    cleaned = normalize_text(cleaned)
    if not cleaned:
        return ''
    if len(cleaned) > MAX_TITLE_CHARS:
        cleaned = extract_short_title(cleaned, max_chars=TITLE_EXTRACT_CHARS)
    return re.sub(r'\s+', ' ', cleaned).strip().casefold()


def _wechat_item_rank(item):
    """Higher tuple wins when deduplicating same-account WeChat articles across WeChat2RSS & WeRead."""
    blocks = item.get('blocks')
    has_blocks = int(isinstance(blocks, list) and len(blocks) > 0)
    b_text_len = len(blocks_text(blocks).strip()) if has_blocks else 0
    b_count = len(blocks) if has_blocks else 0
    body_len = len((item.get('body') or '').strip())
    has_local = int(
        bool(item.get('image_local'))
        or any(isinstance(b, dict) and bool(b.get('local')) for b in (blocks or ()))
    )
    has_image = int(bool(item.get('image')))
    blogger = item.get('blogger') if isinstance(item.get('blogger'), dict) else {}
    matches_name = int(bool(item.get('source_name')) and blogger.get('display_name') == item.get('source_name'))
    fetched = parse_time(item.get('fetched_at'))
    fetched_ts = fetched.timestamp() if fetched is not None else float('-inf')
    return (has_blocks, b_text_len, b_count, body_len, has_local, has_image, matches_name, fetched_ts, str(item.get('id') or ''))


def dedupe_wechat_items(items, *, window=WECHAT_DEDUP_WINDOW):
    """Deduplicate same-account WeChat articles sharing normalized title within `window`.

    Resolves WeChat2RSS (__biz=...) vs WeRead (MP_WXS_...) multi-ID/URL duplicates while
    strictly preserving distinct articles, cross-account articles, and articles outside `window`.
    Always prefers the copy carrying full-text `blocks`, independent of input order.
    """
    if not items:
        return []
    buckets = {}
    passthrough_indices = set()
    for idx, item in enumerate(items):
        blogger = item.get('blogger') if isinstance(item, dict) else None
        is_wechat = item.get('kind') == 'post' and isinstance(blogger, dict) and blogger.get('platform') == 'wechat'
        if not is_wechat:
            passthrough_indices.add(idx)
            continue
        sid = item.get('source_id') or f'wechat-{blogger.get("handle") or ""}'
        ntitle = _wechat_norm_title(item.get('title'))
        when = parse_time(item.get('published_at'))
        if not ntitle or when is None:
            passthrough_indices.add(idx)
            continue
        buckets.setdefault((sid, ntitle), []).append((when, str(item.get('id') or ''), idx, item))

    keep_indices = set(passthrough_indices)
    for entries in buckets.values():
        entries.sort(key=lambda row: (row[0], row[1]))
        clusters = []
        for entry in entries:
            when = entry[0]
            if clusters and when - clusters[-1][0][0] <= window:
                clusters[-1].append(entry)
            else:
                clusters.append([entry])
        for cluster in clusters:
            winner = max(cluster, key=lambda row: _wechat_item_rank(row[3]))
            keep_indices.add(winner[2])
    return [item for idx, item in enumerate(items) if idx in keep_indices]

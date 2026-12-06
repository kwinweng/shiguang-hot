"""Chinese-first public projection for official web news; never mutate source snapshots."""
import re
from copy import deepcopy
from functools import lru_cache

from rebang.bloggers.common import summary_of
from rebang.contract import load_channels
from rebang.contract.schema import valid_body_blocks

# Keep the character classes in sync with the browser gate in web-v11/lib.js.
_GATE_SPACE = r'\t-\r\x1c-\x20\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff'
_URL = re.compile(rf'https?://[^{_GATE_SPACE}《》「」“”‘’，。、；：！？（）【】<>]+')
_NON_SPACE = re.compile(rf'[^{_GATE_SPACE}]')
_HAN = re.compile(r'[㐀-鿿]')
_LATIN_WORD = re.compile(r'[A-Za-zÀ-ÖØ-öø-ÿ]+')
_LATIN_PROSE = re.compile(rf'(?:^|[^A-Za-z])[A-Za-z]{{2,}}(?:[{_GATE_SPACE}]+[A-Za-z]{{2,}}){{2,}}(?![A-Za-z])')
_REPO = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z')


@lru_cache(maxsize=1)
def web_sources():
    return frozenset(source['id'] for channel in load_channels()['channels'] for source in channel['sources']
                     if source['type'] in ('feed', 'page'))


def is_web_news(item):
    return item.get('kind') == 'news' and item.get('source_id') in web_sources()


def chinese_text(text):
    """Conservative check, not language detection: reject English prose and untranslated lines.

    Allow terms like BBC and AI in Chinese text, as well as separate URLs and numeric lines.
    """
    plain = _URL.sub('', text) if isinstance(text, str) else ''
    return bool(_HAN.search(plain)) and all(
        not _LATIN_PROSE.search(line) and len(_LATIN_WORD.findall(line)) <= max(3, len(_HAN.findall(line)))
        and (not _LATIN_WORD.search(line) or _HAN.search(line)) for line in plain.split('\n')
    )


def _block_texts(blocks, *, captions=False):
    for block in blocks if isinstance(blocks, list) else ():
        if not isinstance(block, dict):
            continue
        kind = block.get('type')
        if kind in ('p', 'h', 'quote', 'pre'):
            yield block.get('text')
        elif kind in ('ul', 'ol') and isinstance(block.get('items'), list):
            yield from block['items']
        elif captions and kind == 'img':
            yield block.get('alt')


def has_text(text):
    return isinstance(text, str) and bool(_NON_SPACE.search(_URL.sub('', text)))


def _all_chinese(texts):
    return all(not has_text(text) or chinese_text(text) for text in texts)


def _repo_title(item):
    return item.get('source_id') == 'github-trending' and bool(_REPO.fullmatch(item.get('title') or ''))


def native_title(item):
    lang = item.get('lang') or ''
    return _repo_title(item) or ((lang.startswith('zh') or lang == 'mul') and chinese_text(item.get('title')))


def native_summary(item):
    return _all_chinese([item.get('summary')])


def native_body(item):
    blocks = item.get('blocks')
    return _all_chinese(_block_texts(blocks, captions=True) if blocks else [item.get('body')])


def needs_translation(item):
    if not is_web_news(item):
        return False
    return not (native_title(item) and native_summary(item) and native_body(item))


def web_language(item):
    """Reconcile the language hint with the fields needed for Chinese release."""
    lang = item.get('lang') or ''
    if lang.startswith('zh'):
        return 'mul' if needs_translation(item) else lang
    if _repo_title(item) and not needs_translation(item):
        return 'zh'
    return lang


def _comparison_text(text):
    return re.sub(r'[^\w]+', '', _URL.sub('', text)).casefold() if isinstance(text, str) else ''


def has_chinese_body(text):
    """A-331 allows mixed prose; this is not a translation completeness check."""
    return isinstance(text, str) and bool(_HAN.search(_URL.sub('', text)))


def usable_article_translation(item, text, title, *summaries):
    if not has_chinese_body(text):
        return False
    source = _comparison_text(item.get('body'))
    if source and source == _comparison_text(item.get('summary')):
        return False
    # Compare visible text, including both title/summary orders and pasted original prose.
    comparison = _comparison_text(text)
    copies = {_comparison_text(part) for part in (item.get('body'), item.get('title'),
                                                   item.get('summary'), title, *summaries)} - {''}
    for copied in sorted(copies, key=lambda part: (-len(part), part)):
        comparison = comparison.replace(copied, '')
    return bool(_HAN.search(comparison))


def _translated_body(item, tr, title, summary):
    blocks = '\n'.join(text for text in _block_texts(tr.get('blocks')) if isinstance(text, str))
    return next((text for text in (tr.get('body'), blocks)
                 if usable_article_translation(item, text, title, summary, tr.get('summary'))), '')


def public_item(item):
    """Project Chinese web news using the A-331 body gate for foreign-language articles."""
    if not is_web_news(item):
        return item
    raw = item.get('translation')
    tr = raw if item.get('translated') is True and isinstance(raw, dict) else {}
    keep_title, keep_summary = native_title(item), native_summary(item)
    if not keep_title and not chinese_text(tr.get('title')):
        return None
    translated_summary = chinese_text(tr.get('summary')) and tr.get('summary_source') == item.get('summary')
    title = item['title'] if keep_title else tr['title']
    summary = (item.get('summary') or '') if keep_summary else tr['summary'] if translated_summary else ''
    texts = (item.get('body'), *_block_texts(item.get('blocks'), captions=True))
    source = item.get('web_body_source')
    projection = {key: value for key, value in item.items() if key not in ('web_body_pending', 'web_body_source')}
    native_article = keep_title and (native_body(item) or (
        keep_summary and any(chinese_text(line) for text in (item.get('body'), *_block_texts(item.get('blocks')))
                             if isinstance(text, str) for line in text.splitlines())))
    if source is not None and not native_article:
        body = _translated_body(item, tr, title, summary) if source == 'article' else ''
        if not body:
            return None
        localized = {key: tr[key] for key in ('engine', 'label') if key in tr}
        localized.update(title=title, summary=summary, body=body)
        if not keep_summary and translated_summary:
            localized['summary_source'] = item.get('summary')
        return {**projection, 'body': '', 'blocks': [], 'summary': item['summary'] if translated_summary else summary,
                'lang': web_language(item), 'translated': True, 'translation': localized}

    if not keep_summary and not translated_summary:
        return None
    # Native Chinese and legacy previews retain their previous projection.
    pending = any(isinstance(text, str) and _NON_SPACE.search(text) for text in texts)
    if item.get('blocks'):
        projection['blocks'] = []
    if pending:
        projection.update(body='', blocks=[], web_body_pending=True)
    if keep_title and keep_summary:
        return {**projection, 'translated': False, 'translation': None} if item.get('translated') else projection
    localized = {key: tr[key] for key in ('engine', 'label') if key in tr}
    localized.update(title=item['title'] if keep_title else tr['title'],
                     summary=(item.get('summary') or '') if keep_summary else tr['summary'])
    if not keep_summary:
        localized['summary_source'] = item.get('summary')
    if pending:
        localized['body_pending'] = True
        projection['web_body_pending'] = True
    return {**projection, 'lang': web_language(item), 'translated': True, 'translation': localized}


_PUBLIC_CLAUSE = re.compile(r'[。！？；，!?;:：、\n《》「」『』【】“”（）()\[\]{}]+')
_PUBLIC_PHRASE = re.compile(r'[A-Za-zÀ-ÖØ-öø-ÿ]+[\s,.]+[A-Za-zÀ-ÖØ-öø-ÿ]+')
# Exact product names are not prose. Do not exempt arbitrary title-case phrases.
_PUBLIC_PRODUCT = re.compile(r'(?<![\w\-])Apple Watch(?![A-Za-z0-9_\-])', re.ASCII)


def public_text(text):
    """Fail closed on English clauses, even inside otherwise Chinese prose."""
    plain = _PUBLIC_PRODUCT.sub(' ', _URL.sub('', text)) if isinstance(text, str) else ''
    return chinese_text(plain) and not _PUBLIC_PHRASE.search(plain) and all(
        not _LATIN_WORD.search(part) or _HAN.search(part) for part in _PUBLIC_CLAUSE.split(plain))


def _public_optional(text):
    if not isinstance(text, str):
        return text is None
    return not any(ch.isalpha() for ch in _URL.sub('', text)) or public_text(text)


def _native_optional(text):
    if not isinstance(text, str):
        return text is None
    return not any(ch.isalpha() for ch in _URL.sub('', text)) or chinese_text(text)


def _hotsearch_text(text, *, required=False):
    if not isinstance(text, str):
        return not required and text is None
    plain = _URL.sub('', text)
    if not _NON_SPACE.search(plain):
        return not required
    return bool(_HAN.search(plain)) or not _LATIN_PROSE.search(plain)


def requires_chinese_release(item):
    """Return True when a news/post item is foreign or untranslated and needs the strict release gate."""
    lang_prefix = (item.get('lang') or '').lower().split('-', 1)[0]
    if lang_prefix and lang_prefix not in ('zh', 'mul', 'und'):
        return True
    if lang_prefix == 'mul' and item.get('translated') is True:
        return True
    web = is_web_news(item)
    if not web and item.get('kind') != 'post':
        return False
    # Feed posters can derive their language hint from just the headline and excerpt.
    texts = tuple(_block_texts(item.get('blocks'))) or (item.get('body'),)
    plain = ' '.join(_URL.sub('', text) for text in texts if isinstance(text, str))
    if not _HAN.search(plain) and len(_LATIN_WORD.findall(plain)) >= 2:
        return True
    if not web:
        source_title = item.get('title') or ''
        title_plain = _URL.sub('', source_title)
        if has_text(source_title) and not _HAN.search(title_plain) and _LATIN_WORD.search(title_plain):
            return True
        if not has_text(plain):
            summary_plain = _URL.sub('', item.get('summary') or '')
            if not _HAN.search(summary_plain) and len(_LATIN_WORD.findall(summary_plain)) >= 2:
                return True
        return False
    # A repository slug is not evidence of a Chinese description.
    if _repo_title(item):
        return not (native_summary(item) and native_body(item))
    keep_title = native_title(item)
    keep_summary = native_summary(item)
    keep_body = native_body(item) or (
        keep_summary and any(chinese_text(line) for text in (item.get('body'), *_block_texts(item.get('blocks')))
                             if isinstance(text, str) for line in text.splitlines()))
    return not (keep_title and keep_summary and keep_body)


def _has_media(item, blocks):
    blogger = item.get('blogger')
    media = blogger.get('media') if isinstance(blogger, dict) else None
    return bool(
        (isinstance(item.get('image'), dict) and item['image'].get('url'))
        or (isinstance(item.get('image_local'), dict) and item['image_local'].get('path'))
        or (isinstance(media, list) and any(isinstance(m, dict) and m.get('url') for m in media))
        or any(isinstance(b, dict) and b.get('type') == 'img' and b.get('src') for b in blocks)
    )


def _fields(row, *keys):
    return {key: row[key] for key in keys if key in row}


def _public_discussion(container, *, strict=True):
    if not isinstance(container, dict):
        return
    check_text = public_text if strict else chinese_text
    check_optional = _public_optional if strict else _native_optional
    quote = container.get('quote')
    if 'quote' in container:
        container['quote'] = (_fields(quote, 'handle', 'text', 'display_name', 'avatar', 'published_at',
                                      'url', 'kind', 'source_name')
                              if isinstance(quote, dict) and check_text(quote.get('text')) else None)
    if 'comments' in container:
        comments = []
        raw_comments = container['comments'] if isinstance(container['comments'], list) else ()
        for row in raw_comments:
            if not isinstance(row, dict):
                continue
            comment = _fields(row, 'id', 'handle', 'text', 'display_name', 'avatar', 'published_at', 'url',
                              'like', 'reply_to', 'reply_to_id', 'reply_text')
            translated = row.get('text_zh', '')
            if public_text(translated):
                comment['text'] = comment['text_zh'] = translated
            elif not check_text(comment.get('text')):
                continue
            if not check_optional(comment.get('reply_text')):
                comment.pop('reply_text', None)
            comments.append(comment)
        container['comments'] = comments
    if 'media' in container:
        container['media'] = [_fields(row, 'type', 'url', 'preview_url', 'duration_ms', 'width', 'height',
                                     'local', 'preview_local') for row in (container['media'] or [])
                              if isinstance(row, dict)]


def _complete_translation(item, tr, title, summary, source_body, source_summary, source_blocks):
    def usable(candidate):
        if not public_text(candidate):
            return False
        body_is_summary = item['kind'] == 'post' and source_summary == summary_of(source_body)
        if body_is_summary and source_body and summary_of(candidate) == summary:
            return _comparison_text(candidate) not in {
                _comparison_text(value) for value in (source_body, item.get('title'), title, tr.get('title'))}
        return usable_article_translation(item, candidate, title, summary, tr.get('title'), tr.get('summary'))

    layout = tr.get('blocks') or []
    source_parts = tuple(t for t in _block_texts(source_blocks) if has_text(t)) or tuple(
        line for line in source_body.splitlines() if has_text(line))
    layout_parts = tuple(t for t in _block_texts(layout) if has_text(t)) if valid_body_blocks(layout) else ()
    layout_text = '\n'.join(layout_parts) if len(layout_parts) >= len(source_parts) else ''
    plain = tr.get('body')
    if usable(plain):
        # A shorter layout must not override a good plain-text body in the browser.
        matching_layout = usable(layout_text) and _comparison_text(plain) == _comparison_text(layout_text)
        return plain, layout if matching_layout else []
    return (layout_text, layout) if usable(layout_text) else ('', [])


def site_item(item):
    """The one publication boundary: validate text, then serialize only the Chinese rendition."""
    if not isinstance(item, dict):
        return None
    kind = item.get('kind')
    if kind not in ('news', 'post', 'hotsearch'):
        return None
    if kind == 'hotsearch':
        if not _hotsearch_text(item.get('title'), required=True) or not _hotsearch_text(item.get('summary')):
            return None
        keys = ('title', 'summary', 'url', 'rank', 'pinned', 'hot_score', 'image', 'hot_label')
        return {key: item[key] for key in keys if key in item
                and (key != 'hot_label' or _hotsearch_text(item[key]))}
    source_title = item.get('title')
    source_summary = item.get('summary')
    source_body = item.get('body')
    if any(value is not None and not isinstance(value, str) for value in (source_title, source_summary, source_body)):
        return None
    source_title = source_title or ''
    source_summary = source_summary or ''
    source_body = source_body or ''
    source_blocks = item.get('blocks')
    if source_blocks is None:
        source_blocks = []
    elif not isinstance(source_blocks, list):
        return None
    tr = item.get('translation') if item.get('translated') is True else None
    tr = tr if isinstance(tr, dict) else {}
    untitled = not source_title and item['kind'] == 'post'
    web = is_web_news(item)
    placeholder = source_body.strip() == '正文待译'
    body_parts = [source_body if not placeholder else '', *_block_texts(source_blocks)]
    has_body = any(has_text(text) for text in body_parts)
    strict = requires_chinese_release(item)
    if not strict:
        title, summary, body, blocks = source_title, source_summary, source_body, source_blocks
        if placeholder:
            if item['kind'] != 'post' or not has_chinese_body(summary):
                return None
            body = ''
        if untitled:
            blogger = item.get('blogger')
            quote = blogger.get('quote') if isinstance(blogger, dict) else None
            quote_text = quote.get('text') if isinstance(quote, dict) else None
            safe_quote_text = quote_text if chinese_text(quote_text) else None
            excerpts = (summary, *body.splitlines(), *_block_texts(blocks), safe_quote_text)
            title = next((summary_of(text) for text in excerpts if has_chinese_body(text)), '')
            if not has_chinese_body(summary):
                summary = title
        if _repo_title(item) and title in (None, '', source_title) and chinese_text(summary):
            title = f'{source_title} · {summary}'
        if not has_text(title) and not (untitled and _has_media(item, blocks)):
            return None
        localized = False
    else:
        native_title_ready = untitled or public_text(source_title) or _repo_title(item)
        native_summary_ready = _public_optional(source_summary)
        title = source_title if public_text(source_title) else tr.get('title')
        summary = source_summary if native_summary_ready else tr.get('summary')
        if not native_summary_ready and not public_text(summary):
            return None
        if not native_summary_ready and web and tr.get('summary_source') != source_summary:
            return None
        summary = summary or ''
        pending = item.get('web_body_pending') is True or tr.get('body_pending') is True
        native_body_ready = all(_public_optional(text) for text in body_parts)
        if item.get('web_body_source') in ('summary', 'unknown') or not has_body or placeholder:
            return None
        if native_body_ready and not any(public_text(text) for text in body_parts):
            return None
        needs_body = not native_body_ready
        body, blocks = source_body, source_blocks
        if needs_body:
            if pending or (web and item.get('web_body_source') != 'article' and any(
                    block.get('local') for block in source_blocks if isinstance(block, dict))):
                return None
            body, blocks = _complete_translation(item, tr, title, summary, source_body, source_summary, source_blocks)
            if not body:
                return None
        if untitled:
            blogger = item.get('blogger')
            quote = blogger.get('quote') if isinstance(blogger, dict) else None
            quote_text = quote.get('text') if isinstance(quote, dict) else None
            excerpts = (summary, *body.splitlines(), *_block_texts(blocks), quote_text)
            title = next((summary_of(text) for text in excerpts if public_text(text)), '')
            if not public_text(summary):
                summary = title
        if _repo_title(item) and title in (None, '', source_title) and public_text(summary):
            title = f'{source_title} · {summary}'
        if not public_text(title):
            return None
        localized = bool(tr) and (not native_title_ready or not native_summary_ready or needs_body)

    if web and not has_body:
        blocks = []  # Image/divider-only extraction is not a public article body.
    keep = ('id', 'kind', 'channel', 'source_id', 'source_name', 'url', 'published_at', 'fetched_at',
            'image', 'image_local', 'blogger', 'tg', 'quote', 'fold_preferred', 'highlight', 'highlight_date')
    out = {key: deepcopy(item[key]) for key in keep if key in item}
    if item['kind'] == 'post':
        if 'body_status' in item:  # Legacy blogger metadata, not a news body status or visible text.
            out['body_status'] = deepcopy(item['body_status'])
        if not source_title and not localized:
            title = ''  # A native untitled post keeps the text-led card layout.
    out.update(title=title, summary=summary, body=body, blocks=deepcopy(blocks), lang='zh',
               translated=localized, chinese_release=True)
    if localized:
        out['translation'] = {'title': title, 'summary': summary, 'body': body,
                              'engine': tr.get('engine', ''), 'label': '机器翻译'}
    if isinstance(out.get('blogger'), dict):
        out['blogger'] = _fields(out['blogger'], 'platform', 'handle', 'display_name', 'avatar', 'avatar_local',
                                 'verified', 'metrics', 'media', 'quote', 'comments')
    if isinstance(out.get('tg'), dict):
        out['tg'] = _fields(out['tg'], 'views', 'views_label', 'reactions', 'comments_total', 'comments',
                            'media', 'video_unavailable', 'fetched_at')
    source_locals = {b['src']: b['local'] for b in source_blocks
                     if isinstance(b, dict) and b.get('type') == 'img' and isinstance(b.get('local'), dict)}
    out['blocks'] = [_fields(block, 'type', 'text', 'level', 'items', 'src', 'width', 'height', 'alt', 'missing')
                     for block in out['blocks'] if isinstance(block, dict)]
    for block in out['blocks']:
        if block.get('type') == 'img' and block.get('src') in source_locals:
            block['local'] = deepcopy(source_locals[block['src']])
    for key, fields in (('image', ('url', 'width', 'height', 'alt')),
                        ('image_local', ('path', 'rel', 'width', 'height', 'alt'))):
        if isinstance(out.get(key), dict):
            out[key] = _fields(out[key], *fields)
    alt_ok = _public_optional if strict else _native_optional
    for image in (out.get('image'), out.get('image_local'), *out['blocks']):
        if isinstance(image, dict) and not alt_ok(image.get('alt')):
            image.pop('alt', None)
    for container in (out, out.get('blogger'), out.get('tg')):
        _public_discussion(container, strict=strict)
    return out

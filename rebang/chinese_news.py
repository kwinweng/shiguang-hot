"""Chinese-first public projection for official web news; never mutate source snapshots."""
import re
from functools import lru_cache

from rebang.contract import load_channels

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

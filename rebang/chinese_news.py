"""Chinese-first public projection for official web news; never mutate source snapshots."""
import re
from copy import deepcopy
from functools import lru_cache

from rebang.bloggers.common import summary_of
from rebang.contract import load_bloggers, load_channels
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


@lru_cache(maxsize=1)
def _preview_accounts():
    return frozenset(
        (platform['id'], account['handle'])
        for platform in load_bloggers()['platforms']
        for account in platform['accounts']
        if account.get('preview_policy')
    )


def _is_preview_post(item):
    if item.get('kind') != 'post':
        return False
    blogger = item.get('blogger')
    if not isinstance(blogger, dict):
        return False
    platform = blogger.get('platform')
    return platform in ('blog', 'youtube') or (platform, blogger.get('handle')) in _preview_accounts()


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
    if item.get('web_body_source') in ('paid_preview', 'unverified_article'):
        return None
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


_EMAIL = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+')
_TAG_OR_HANDLE = re.compile(r'(?<![A-Za-z0-9_])[#@][A-Za-z0-9_]+…*')
_CLIPPED_URL = re.compile(rf'(?:^|[{_GATE_SPACE}:：\-~])(?:https?://[^{_GATE_SPACE}]*|https?|htt|ht|h)…+$')
_CITATION = re.compile(r'\b[A-Z][A-Za-zÀ-ÖØ-öø-ÿ-]*,?\s+et\s+al\.?(?:\s+\d{4})?')
_CODE_TOKEN = re.compile(r'\b[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+\(\)|\b[A-Za-z0-9_]+\.js\b')
_MODEL_CODE = re.compile(r'(?<![A-Za-z])[A-Za-z]\d+[A-Za-z0-9-]*|\b\d+[A-Za-z]\b')
_SENTENCE_SPLIT = re.compile(r'[。！？；\n]+')
_BRACKET_GROUP = re.compile(r'[（(\[【《「『]([^）)\]】》」』]+)[）)\]】》」』]')
_ALPHA_TOKEN = re.compile(r'[A-Za-zÀ-ÖØ-öø-ÿ]{2,}(?:-[A-Za-zÀ-ÖØ-öø-ÿ]{2,})*')
_LATIN_RUN = re.compile(
    rf'[A-Za-zÀ-ÖØ-öø-ÿ]{{2,}}(?:-[A-Za-zÀ-ÖØ-öø-ÿ]{{2,}})*'
    rf'(?:[{_GATE_SPACE},]+[A-Za-zÀ-ÖØ-öø-ÿ]{{2,}}(?:-[A-Za-zÀ-ÖØ-öø-ÿ]{{2,}})*)+'
)
_EN_PUNCT_CLAUSE = re.compile(rf'([A-Za-zÀ-ÖØ-öø-ÿ]+(?:[{_GATE_SPACE}]+[A-Za-zÀ-ÖØ-öø-ÿ]+)*)\s*[!?]')
_EN_CLAUSE_WORDS = frozenset({
    'is', 'are', 'was', 'were', 'be', 'been', 'being',
    'have', 'has', 'had', 'do', 'does', 'did', 'will', 'would', 'should', 'could', 'can', 'cannot',
    'this', 'that', 'these', 'those', 'they', 'them', 'their', 'we', 'our', 'you', 'your',
    'please', 'try', 'again', 'keep', 'stop', 'read', 'click', 'subscribe', 'thank', 'thanks',
    'hello', 'welcome', 'sorry', 'stayed', 'review', 'previous', 'draft', 'sentence', 'english',
})
_TITLE_CONNECTORS = frozenset({'of', 'the', 'and', 'for', 'in', 'on', 'at', 'to'})


def _has_upper(word):
    return any('A' <= ch <= 'Z' for ch in word)


def _is_proper_phrase(words):
    """Allow short embedded product/brand/person/technical names, reject English prose."""
    if len(words) <= 1:
        return True
    if len(words) > 4:
        return False
    if any(word.casefold() in _EN_CLAUSE_WORDS for word in words):
        return False
    if len(words) == 2:
        return True
    if len(words) == 3:
        if all(_has_upper(word) for word in words):
            return True
        return _has_upper(words[0]) and words[1] in _TITLE_CONNECTORS and _has_upper(words[2])
    return all(_has_upper(word) for word in words)


def public_text(text):
    """Fail closed on English sentences and untranslated prose, while allowing short embedded proper nouns."""
    if not isinstance(text, str):
        return False
    plain = _URL.sub(' / ', text)
    plain = _EMAIL.sub(' / ', plain)
    plain = _TAG_OR_HANDLE.sub(' ', plain)
    plain = _CLIPPED_URL.sub('', plain)
    plain = _CITATION.sub(' / ', plain)
    if not _HAN.search(plain):
        return False
    for line in plain.split('\n'):
        han_chars = _HAN.findall(line)
        if _LATIN_WORD.search(line) and not han_chars:
            return False
        line_clean = _MODEL_CODE.sub(' / ', _CODE_TOKEN.sub(' / ', line))
        if len(_ALPHA_TOKEN.findall(line_clean)) > max(3, len(han_chars)):
            return False
    for seg in _SENTENCE_SPLIT.split(plain):
        seg_s = seg.strip()
        if not seg_s or not _LATIN_WORD.search(seg_s) or _HAN.search(seg_s):
            continue
        match = re.fullmatch(r'[（(]([^）)]+)[）)]', seg_s)
        if match and not any(ch in match.group(1) for ch in '!?'):
            inner = _MODEL_CODE.sub(' ', re.sub(r'^feat\.\s*', '', match.group(1).strip(), flags=re.I))
            words = _ALPHA_TOKEN.findall(inner)
            if words and _is_proper_phrase(words):
                continue
        return False
    for match in _BRACKET_GROUP.finditer(plain):
        inner = match.group(1)
        if _LATIN_WORD.search(inner) and not _HAN.search(inner):
            stripped = inner.strip()
            if any(ch in stripped for ch in '!?') or (
                    stripped.endswith('.') and not re.search(r'\b(?:Inc|Ltd|Corp|Co|Jr|Sr|Dr|Mr|Ms|U\.S|U\.K)\.$', stripped)):
                return False
            inner_clean = _MODEL_CODE.sub(' ', re.sub(r'^feat\.\s*', '', stripped, flags=re.I))
            words = _ALPHA_TOKEN.findall(inner_clean)
            if words and not _is_proper_phrase(words):
                return False
    check = _MODEL_CODE.sub(' / ', _CODE_TOKEN.sub(' / ', plain))
    for match in _LATIN_RUN.finditer(check):
        run = match.group(0)
        if ',' in run or not _is_proper_phrase(_ALPHA_TOKEN.findall(run)):
            return False
    for match in _EN_PUNCT_CLAUSE.finditer(check):
        words = _ALPHA_TOKEN.findall(match.group(1))
        if words and (any(word.casefold() in _EN_CLAUSE_WORDS for word in words) or not _is_proper_phrase(words)):
            return False
    return True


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


def _prose_texts(blocks, *, captions=False):
    """Extract prose text from blocks, excluding literal <pre> code snippets."""
    for block in blocks if isinstance(blocks, list) else ():
        if not isinstance(block, dict):
            continue
        kind = block.get('type')
        if kind in ('p', 'h', 'quote'):
            yield block.get('text')
        elif kind in ('ul', 'ol') and isinstance(block.get('items'), list):
            yield from block['items']
        elif captions and kind == 'img':
            yield block.get('alt')


_VERSION_NUM = re.compile(r'(?<![A-Za-z])v?\d+(?:\.\d+)+[A-Za-z0-9-]*\b', re.I)
_ATTR_PREFIX = re.compile(r'^\s*(?:[—–\-|•·(\[]\s*)?(?:via|from|by|source|credit|author)\s*[:：]?\s+', re.I)
_END_ABBREV = re.compile(r'\b(?:Inc|Ltd|Corp|Co|Jr|Sr|Dr|Mr|Ms|U\.S|U\.K)\.$')


def _strip_non_prose(text):
    plain = _URL.sub(' ', text)
    plain = _EMAIL.sub(' ', plain)
    plain = _TAG_OR_HANDLE.sub(' ', plain)
    plain = _CLIPPED_URL.sub('', plain)
    plain = _CITATION.sub(' ', plain)
    plain = _CODE_TOKEN.sub(' ', plain)
    plain = _VERSION_NUM.sub(' ', plain)
    plain = _MODEL_CODE.sub(' ', plain)
    return plain


def is_short_proper_title(title):
    """Allow short brand/product/tool names (including version numbers like 2.0 / v3.2) as native-Chinese post titles."""
    if not isinstance(title, str) or not title.strip():
        return False
    plain = _strip_non_prose(title).strip()
    if not plain or _HAN.search(plain):
        return False
    if _REPO.fullmatch(title.strip()):
        return True
    cleaned = _END_ABBREV.sub('', plain).strip()
    if any(ch in cleaned for ch in '.!?;,'):
        return False
    words = _LATIN_WORD.findall(cleaned)
    if not (1 <= len(words) <= 5):
        return False
    if any(word.casefold() in _EN_CLAUSE_WORDS for word in words):
        return False
    if len(words) == 1:
        return True
    if len(words) == 2:
        return any(_has_upper(word) for word in words)
    return all(_has_upper(word) or word in _TITLE_CONNECTORS for word in words) and _has_upper(words[0]) and _has_upper(words[-1])


def _is_short_attribution_line(line):
    stripped = line.strip()
    if not _ATTR_PREFIX.match(stripped):
        return False
    rest = _ATTR_PREFIX.sub('', stripped).strip(' )]}.,;:')
    if not rest:
        return False
    cleaned = _END_ABBREV.sub('', rest).strip()
    if any(ch in cleaned for ch in '.!?;,'):
        return False
    words = _LATIN_WORD.findall(cleaned)
    return 1 <= len(words) <= 4 and not any(word.casefold() in _EN_CLAUSE_WORDS for word in words)


def has_untranslated_english(text):
    """Detect untranslated English paragraphs or embedded prose per line, while allowing short tags/attributions/proper names."""
    if not isinstance(text, str) or not text.strip():
        return False
    for raw_line in text.splitlines():
        line = _strip_non_prose(raw_line)
        words = _LATIN_WORD.findall(line)
        if not words:
            continue
        han = len(_HAN.findall(line))
        if han == 0:
            if _is_short_attribution_line(line) or is_short_proper_title(raw_line):
                continue
            return True
        for match in _LATIN_RUN.finditer(line):
            run = match.group(0)
            run_words = _ALPHA_TOKEN.findall(run)
            if len(run_words) >= 5:
                return True
            if len(run_words) >= 4 and (',' in run or not _is_proper_phrase(run_words)):
                return True
            if ',' in run and len(run_words) >= 3 and any(word.casefold() in _EN_CLAUSE_WORDS for word in run_words):
                return True
        for match in _EN_PUNCT_CLAUSE.finditer(line):
            punct_words = _ALPHA_TOKEN.findall(match.group(1))
            if len(punct_words) >= 3 and (any(word.casefold() in _EN_CLAUSE_WORDS for word in punct_words)
                                          or not _is_proper_phrase(punct_words)):
                return True
        if len(words) >= 6 and sum(len(w) for w in words) > han * 4 and bool(_LATIN_PROSE.search(line)):
            return True
    return False


def is_english_dominant(text):
    """Detect untranslated English prose (per-paragraph or overall English-only text)."""
    if not isinstance(text, str):
        return False
    if has_untranslated_english(text):
        return True
    plain = _strip_non_prose(text)
    words = _LATIN_WORD.findall(plain)
    if not words:
        return False
    han = len(_HAN.findall(plain))
    if han == 0:
        return len(words) >= 2
    letters = sum(len(w) for w in words)
    return len(words) >= 6 and letters > han * 4 and bool(_LATIN_PROSE.search(plain))


def _native_chinese_prose(text):
    """Native Chinese prose/quote: contains Chinese and has no untranslated English paragraphs or embedded English sentences."""
    if not isinstance(text, str):
        return False
    plain = _URL.sub('', text)
    return bool(_HAN.search(plain)) and not has_untranslated_english(text)


def public_bio(bio, bio_zh=None):
    """Return Chinese-safe channel bio for profile header; fail closed on untranslated English bios."""
    if isinstance(bio_zh, str) and bio_zh.strip() and public_text(bio_zh):
        return bio_zh.strip()
    if not isinstance(bio, str) or not bio.strip():
        return None
    if is_english_dominant(bio):
        return None
    return bio.strip() if _native_chinese_prose(bio) or not any(ch.isalpha() for ch in _URL.sub('', bio)) else None


def _is_bare_tg_forward(item, has_body, source_summary):
    quote = item.get('quote')
    return (
        item.get('kind') == 'post'
        and isinstance(quote, dict)
        and quote.get('kind') == 'forward'
        and not has_body
        and not has_text(source_summary)
    )


def _native_zh_post(item, lang_prefix, plain, source_title, source_summary, quote_text=''):
    """Return True when a post has a short proper-noun title (e.g. Cloudflare Workers, Claude Code 2.0) + genuine Chinese body."""
    if item.get('kind') != 'post' or item.get('translated') is True or lang_prefix not in ('zh', 'mul', ''):
        return False
    if not is_short_proper_title(source_title):
        return False
    prose = plain if has_text(plain) else quote_text
    if not _native_chinese_prose(prose):
        return False
    if has_text(source_summary) and not _native_chinese_prose(source_summary):
        return False
    prose_plain = _URL.sub('', prose)
    return len(_HAN.findall(prose_plain)) > len(_LATIN_WORD.findall(prose_plain))


def requires_chinese_release(item):
    """Return True when a news/post item is foreign or untranslated and needs the strict release gate."""
    lang_prefix = (item.get('lang') or '').lower().split('-', 1)[0]
    if lang_prefix and lang_prefix not in ('zh', 'mul', 'und'):
        return True
    web = is_web_news(item)
    if lang_prefix == 'mul' and (item.get('translated') is True or (web and True)):
        return True
    if not web and item.get('kind') != 'post':
        return False
    # Feed posters can derive their language hint from just the headline and excerpt.
    source_blocks = item.get('blocks')
    texts = tuple(_prose_texts(source_blocks) if not web else _block_texts(source_blocks)) or (item.get('body'),)
    plain = '\n'.join(_URL.sub('', text) for text in texts if isinstance(text, str))
    if not _HAN.search(plain) and len(_LATIN_WORD.findall(plain)) >= 2:
        return True
    if not web:
        source_title = item.get('title') or ''
        source_summary = item.get('summary') or ''
        quote = item.get('quote')
        bare_fwd = isinstance(quote, dict) and quote.get('kind') == 'forward' and not has_text(plain) and not has_text(source_summary)
        quote_text = (quote.get('text') or '') if bare_fwd else ''
        if has_untranslated_english(plain):
            return True
        if has_untranslated_english(source_summary):
            return True
        if bare_fwd and has_text(quote_text) and not _native_chinese_prose(quote_text):
            return True
        title_plain = _URL.sub('', source_title)
        if has_text(source_title) and not _HAN.search(title_plain) and _LATIN_WORD.search(title_plain):
            if not _native_zh_post(item, lang_prefix, plain, source_title, source_summary, quote_text):
                return True
        elif has_untranslated_english(source_title):
            return True
        if lang_prefix == 'mul' and not _native_zh_post(item, lang_prefix, plain, source_title, source_summary, quote_text):
            return True
        if not has_text(plain):
            summary_plain = _URL.sub('', source_summary)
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
    check_quote = public_text if strict else _native_chinese_prose
    check_optional = _public_optional if strict else _native_optional
    quote = container.get('quote')
    if 'quote' in container:
        container['quote'] = (_fields(quote, 'handle', 'text', 'display_name', 'avatar', 'published_at',
                                      'url', 'kind', 'source_name')
                              if isinstance(quote, dict) and check_quote(quote.get('text')) else None)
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
    is_tg = item.get('kind') == 'post' and (item.get('blogger') or {}).get('platform') == 'telegram'
    cmp_body = _comparison_text(source_body)
    cmp_src_title = _comparison_text(item.get('title'))
    cmp_src_summary = _comparison_text(source_summary)
    short_tg_single = is_tg and bool(cmp_body) and not cmp_src_summary and cmp_body == cmp_src_title
    short_tg_pair = (is_tg and bool(cmp_body) and bool(cmp_src_summary)
                     and cmp_body in (cmp_src_title + cmp_src_summary, cmp_src_summary))

    def usable(candidate):
        if not public_text(candidate):
            return False
        cmp_cand = _comparison_text(candidate)
        if short_tg_single:
            return cmp_cand != cmp_body
        if short_tg_pair:
            if cmp_cand in (cmp_body, cmp_src_title, cmp_src_summary):
                return False
            if cmp_src_title and cmp_src_title != cmp_src_summary and cmp_cand == _comparison_text(title):
                return False
            return True
        body_is_summary = item['kind'] == 'post' and source_summary == summary_of(source_body)
        if body_is_summary and source_body and summary_of(candidate) == summary:
            return cmp_cand not in {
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
    if item.get('web_body_source') in ('paid_preview', 'unverified_article'):
        return None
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
    bare_forward = _is_bare_tg_forward(item, has_body, source_summary)
    translated_quote_text = None
    strict = requires_chinese_release(item)
    if not strict:
        title, summary, body, blocks = source_title, source_summary, source_body, source_blocks
        if bare_forward:
            q_text = (item.get('quote') or {}).get('text') or ''
            if has_text(q_text) and not _native_chinese_prose(q_text):
                return None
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
        preview_card = _is_preview_post(item) and not pending and not placeholder and (bool(tr) or not has_body)
        if bare_forward:
            if pending or placeholder:
                return None
            q_text = (item.get('quote') or {}).get('text') or ''
            native_quote_ready = _public_optional(q_text)
            if native_quote_ready:
                translated_quote_text = q_text
            else:
                cand_quote = tr.get('quote_text') or tr.get('body') or ''
                if not public_text(cand_quote) or _comparison_text(cand_quote) == _comparison_text(q_text):
                    return None
                translated_quote_text = cand_quote
            body, blocks = '', []
            needs_body = not native_quote_ready
        elif preview_card:
            has_tr_body = has_text(tr.get('body')) or bool(tr.get('blocks'))
            if not has_body or not native_body_ready:
                if has_body and has_tr_body:
                    body, blocks = _complete_translation(item, tr, title, summary, source_body, source_summary, source_blocks)
                    if not body:
                        return None
                else:
                    body, blocks = '', []
            elif not any(public_text(text) for text in body_parts):
                body, blocks = '', []
            else:
                body, blocks = source_body, source_blocks
            needs_body = not native_body_ready or body != source_body
        else:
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
    if isinstance(out.get('quote'), dict):
        if translated_quote_text is not None:
            out['quote']['text'] = translated_quote_text
        elif isinstance(tr.get('quote_text'), str) and public_text(tr['quote_text']):
            out['quote']['text'] = tr['quote_text']
    for container in (out, out.get('blogger'), out.get('tg')):
        _public_discussion(container, strict=strict)
    if bare_forward and not (isinstance(out.get('quote'), dict) and out['quote'].get('text')):
        return None
    return out

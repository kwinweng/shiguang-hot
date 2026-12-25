"""Chinese-first public projection for official web news; never mutate source snapshots."""
import hashlib
import json
import re
import unicodedata
from copy import deepcopy
from datetime import datetime, timedelta
from functools import lru_cache
from urllib.parse import urlsplit

from rebang.bloggers.common import blocks_text, summary_of
from rebang.contract import load_bloggers, load_channels, summary_only_source_ids, zh_hint_source_ids
from rebang.contract.finance_table import (
    SOURCE as FINANCE_TABLE_SOURCE, table_texts, valid_finance_table, without_invalid_table_metadata,
)
from rebang.contract.schema import MEDIA_TYPES, _is_url, valid_body_blocks

# Keep the character classes in sync with the browser gate in web-v11/lib.js.
_GATE_SPACE = r'\t-\r\x1c-\x20\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff'
_URL = re.compile(rf'https?://[^{_GATE_SPACE}《》「」“”‘’，。、；：！？（）【】<>]+')
_NON_SPACE = re.compile(rf'[^{_GATE_SPACE}]')
_HAN = re.compile(r'[㐀-鿿]')
_LATIN_WORD = re.compile(r'[A-Za-zÀ-ÖØ-öø-ÿ]+')
_LATIN_PROSE = re.compile(rf'(?:^|[^A-Za-z])[A-Za-z]{{2,}}(?:[{_GATE_SPACE}]+[A-Za-z]{{2,}}){{2,}}(?![A-Za-z])')
_REPO = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z')


def web_sources():
    return frozenset(source['id'] for channel in load_channels()['channels'] for source in channel['sources']
                     if source['type'] in ('feed', 'page'))


def zh_hint_sources():
    """Return enabled channels.json source IDs explicitly configured with lang_hint='zh' (D1)."""
    return zh_hint_source_ids(load_channels())


def summary_only_sources():
    """Return enabled channels.json source IDs explicitly configured with adapter_config.summary_only=true (D4)."""
    return summary_only_source_ids(load_channels())


def _is_zh_hint_web_news(item):
    return is_web_news(item) and item.get('source_id') in zh_hint_sources()


def _is_summary_only_web_news(item):
    return (
        is_web_news(item)
        and item.get('source_id') in summary_only_sources()
        and item.get('web_body_source') == 'summary_only'
    )


def _zh_hint_has_chinese_content(item):
    blocks = item.get('blocks')
    if isinstance(blocks, list) and blocks:
        if blocks_public_ok(blocks):
            return True
    body = item.get('body')
    if has_text(body) and public_text(body):
        return True
    summary = item.get('summary')
    if has_text(summary) and public_text(summary):
        return True
    return False


@lru_cache(maxsize=1)
def _preview_accounts():
    return frozenset(
        (platform['id'], account['handle'])
        for platform in load_bloggers()['platforms']
        for account in platform['accounts']
        if account.get('preview_policy')
    )


@lru_cache(maxsize=1)
def _full_translate_accounts():
    return frozenset(
        (platform['id'], account['handle'])
        for platform in load_bloggers()['platforms']
        for account in platform['accounts']
        if account.get('full_translate') is True
    )


def _is_preview_post(item):
    if item.get('kind') != 'post':
        return False
    blogger = item.get('blogger')
    if not isinstance(blogger, dict):
        return False
    platform = blogger.get('platform')
    handle = blogger.get('handle')
    if (platform == 'blog' and (platform, handle) in _full_translate_accounts()
            and (platform, handle) not in _preview_accounts()):
        return item.get('subscription_preview') is True
    return platform in ('blog', 'youtube') or (platform, handle) in _preview_accounts()


def is_full_translate_blog(source, public=None, *, preview_policies=None):
    """Return True iff the post is a non-preview full_translate=true blog with full body/blocks."""
    candidates = [c for c in (source, public) if isinstance(c, dict)]
    if not candidates:
        return False
    primary = public if isinstance(public, dict) else source
    if not isinstance(primary, dict) or primary.get('kind') != 'post':
        return False
    blogger = primary.get('blogger')
    if not isinstance(blogger, dict):
        return False
    platform = blogger.get('platform')
    handle = blogger.get('handle')
    if platform != 'blog' or (platform, handle) not in _full_translate_accounts():
        return False
    if (platform, handle) in _preview_accounts():
        return False
    for cand in candidates:
        if cand.get('kind') != 'post':
            return False
        if cand.get('preview_policy') or cand.get('subscription_preview') is True:
            return False
        cand_b = cand.get('blogger')
        if isinstance(cand_b, dict):
            if cand_b.get('platform') != 'blog' or cand_b.get('handle') != handle:
                return False
            if preview_policies and preview_policies.get((cand_b.get('platform'), cand_b.get('handle'))):
                return False
    if isinstance(public, dict):
        if public.get('translated') is not True:
            return False
        pub_blocks = public.get('blocks')
        if not has_text(public.get('body')) and not (isinstance(pub_blocks, list) and len(pub_blocks) > 0):
            return False
    return True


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


def _block_texts(blocks, *, captions=False, finance_tables=False):
    for block in blocks if isinstance(blocks, list) else ():
        if not isinstance(block, dict):
            continue
        kind = block.get('type')
        if finance_tables and valid_finance_table(block):
            yield from table_texts(block['table'])
        elif kind in ('p', 'h', 'quote', 'pre'):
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
    if _repo_title(item):
        return True
    if not (lang.startswith('zh') or lang == 'mul'):
        return False
    title = item.get('title')
    if _is_zh_hint_web_news(item):
        if public_text(title):
            return True
        return (is_short_proper_title(title) or is_proper_list(title)) and _zh_hint_has_chinese_content(item)
    return chinese_text(title)


def native_summary(item):
    summary = item.get('summary')
    if _is_zh_hint_web_news(item):
        return not has_text(summary) or public_text(summary)
    return _all_chinese([summary])


# Sources written in Chinese by their author. Only these may keep bracketed English term glosses.
_NATIVE_CHINESE_SOURCES = frozenset({'chattymoney'})
# Exact terms allowed as a gloss: 中文（money market fund） or （中文，restricted stock units）.
# 新术语须人工确认是术语、不是句子后，再往这里加一行；不要改成按词数或大小写猜。
_NATIVE_GLOSS_TERMS = (
    'money market account',
    'money market fund',
    'restricted stock units',
)
_TERM_GLOSS = re.compile(
    r'(?:(?<=[㐀-鿿])[（(]|[（(][㐀-鿿]+[，,] ?)(?:' + '|'.join(map(re.escape, _NATIVE_GLOSS_TERMS)) + r')[）)]')
_CHINESE_SENTENCE = re.compile(r'[^。！？]*[。！？]?')
_OTHER_SCRIPT = re.compile(r'[\u0370-\u1dff\u3040-\u30ff\uac00-\ud7af]{2,}')
_MAX_GLOSSES_PER_SENTENCE = 2
_MIN_HAN_PER_LATIN_WORD = 2


def _glossed_chinese_line(line):
    """Chinese line whose only extra English is listed term glosses, each inside a finished, mostly Chinese sentence."""
    plain = _URL.sub('', line)
    for sentence in _CHINESE_SENTENCE.findall(plain):
        glosses = len(_TERM_GLOSS.findall(sentence))
        if glosses and (sentence[-1] not in '。！？' or glosses > _MAX_GLOSSES_PER_SENTENCE
                        or len(_HAN.findall(sentence)) < _MIN_HAN_PER_LATIN_WORD * len(_LATIN_WORD.findall(sentence))):
            return False
    return chinese_text(_TERM_GLOSS.sub('（）', plain))


def _native_body_chunk_ok(text, *, native_source=False):
    if not has_text(text):
        return True
    lines = [line for line in text.splitlines() if has_text(line)]
    if native_source and any(_OTHER_SCRIPT.search(_URL.sub('', line)) for line in lines):
        return False
    return bool(lines) and all(chinese_text(line) or _is_native_passthrough_block(line)
                               or (native_source and _glossed_chinese_line(line)) for line in lines)


def native_body(item):
    blocks = item.get('blocks')
    finance_tables = item.get('source_id') == FINANCE_TABLE_SOURCE
    if _is_zh_hint_web_news(item):
        if blocks:
            body_text = blocks_text(blocks)
            if not has_text(body_text):
                return True
            return blocks_public_ok(blocks)
        body_text = item.get('body') or ''
        if not has_text(body_text):
            return True
        return public_text(body_text)
    texts = _block_texts(blocks, captions=True, finance_tables=finance_tables) if blocks else [item.get('body')]
    non_empty = [text for text in texts if has_text(text)]
    if not non_empty:
        return True
    native_source = item.get('source_id') in _NATIVE_CHINESE_SOURCES
    if not all(_native_body_chunk_ok(text, native_source=native_source) for text in non_empty):
        return False
    if all(not any(ch.isalpha() for ch in _URL.sub('', text)) for text in non_empty):
        return True
    return any(
        chinese_text(text) or any(chinese_text(line) for line in text.splitlines() if has_text(line))
        for text in non_empty
    )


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


def _article_block_layout(blocks, *, include_text):
    layout = []
    for block in blocks:
        fields = dict(block)
        # Local image derivatives can be attached independently of the source rendition.
        fields.pop('local', None)
        if not include_text:
            if block['type'] in ('p', 'h', 'quote', 'pre'):
                fields['text'] = None
            elif block['type'] in ('ul', 'ol'):
                fields['items'] = [None] * len(block['items'])
        layout.append(fields)
    return layout


def _verified_article_blocks(item):
    blocks = item.get('blocks')
    body = item.get('body')
    if item.get('web_body_source') != 'article' or not isinstance(blocks, list) or not blocks:
        return []
    # The legacy text is an independent rendition. A damaged or out-of-scope
    # extension must not make the complete text block disappear.
    blocks = without_invalid_table_metadata(blocks)
    if not (valid_body_blocks(blocks) and isinstance(body, str) and body.strip() == blocks_text(blocks).strip()):
        return []
    if not any('table' in b for b in blocks):
        return blocks
    if (item.get('source_id') == FINANCE_TABLE_SOURCE and native_title(item) and native_summary(item)
            and native_body({**item, 'blocks': blocks})):
        return blocks
    return [{k: v for k, v in b.items() if k != 'table'} for b in blocks]


def has_effective_article_blocks(item):
    """Return True when a web article has verified source blocks without table metadata."""
    raw = item.get('blocks')
    if not isinstance(raw, list) or not raw:
        return False
    if any(isinstance(block, dict) and 'table' in block for block in raw):
        return False
    return bool(_verified_article_blocks(item))


def article_blocks_binding(item, translated):
    source = _verified_article_blocks(item)
    if not source or not translated or not valid_body_blocks(translated):
        return None
    if any('table' in block for block in (*source, *translated)):
        return None
    if _article_block_layout(source, include_text=False) != _article_block_layout(translated, include_text=False):
        return None
    pair = [_article_block_layout(blocks, include_text=True) for blocks in (source, translated)]
    payload = json.dumps(pair, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def _bound_article_blocks(item, translation):
    binding = translation.get('blocks_source')
    blocks = translation.get('blocks')
    if not binding or binding != article_blocks_binding(item, blocks):
        return []
    return _article_block_layout(blocks, include_text=True)


def _translated_body(item, tr, title, summary):
    plain = tr.get('body')
    blocks = _bound_article_blocks(item, tr)
    text = blocks_text(blocks)
    if blocks and blocks_public_ok(blocks) and usable_article_translation(
            item, text, title, summary, tr.get('title'), tr.get('summary')):
        for block in blocks:
            if block['type'] == 'img' and not _all_chinese((block.get('alt'),)):
                block.pop('alt', None)
        return text, blocks
    if public_text(plain) and usable_article_translation(
            item, plain, title, summary, tr.get('title'), tr.get('summary')):
        return plain, []
    return '', []


def public_item(item):
    """Project Chinese web news using the A-331 body gate for foreign-language articles."""
    if not is_web_news(item):
        return item
    if item.get('web_body_source') in ('paid_preview', 'unverified_article'):
        return None
    if item.get('web_body_source') == 'summary_only' and item.get('source_id') not in summary_only_sources():
        return None
    summary_only_news = _is_summary_only_web_news(item)
    zh_hint = _is_zh_hint_web_news(item)
    if summary_only_news and not _is_url(item.get('url'), allow_empty=False):
        return None
    item = {**item, 'blocks': _verified_article_blocks(item)}
    raw = item.get('translation')
    tr = raw if item.get('translated') is True and isinstance(raw, dict) else {}
    keep_title, keep_summary = native_title(item), native_summary(item)
    tr_check = public_text if zh_hint else chinese_text
    proper_title_echo = (not keep_title) and is_proper_title_echo(item.get('title'), tr.get('title'))
    if not keep_title and not tr_check(tr.get('title')) and not proper_title_echo:
        return None
    translated_summary = tr_check(tr.get('summary')) and tr.get('summary_source') == item.get('summary')
    title = item['title'] if keep_title else tr['title']
    summary = (item.get('summary') or '') if keep_summary else tr['summary'] if translated_summary else ''
    if summary_only_news and not has_text(summary):
        return None
    texts = (item.get('body'), *_block_texts(item.get('blocks'), captions=True))
    source = item.get('web_body_source')
    projection = {key: value for key, value in item.items() if key not in ('web_body_pending', 'web_body_source')}
    native_prose = native_body(item)
    if zh_hint:
        native_article = keep_title and native_prose
    else:
        native_article = keep_title and (native_prose or (
            keep_summary and any(chinese_text(line) for text in (item.get('body'), *_block_texts(item.get('blocks')))
                                 if isinstance(text, str) for line in text.splitlines())))
    if summary_only_news:
        if not keep_summary and not translated_summary:
            return None
        if proper_title_echo:
            title = compose_proper_web_title(item['title'], summary=summary)
            if not public_text(title):
                return None
        projection['blocks'] = []
        if keep_title and keep_summary:
            return {**projection, 'translated': False, 'translation': None} if item.get('translated') else projection
        localized = {key: tr[key] for key in ('engine', 'label') if key in tr}
        localized.update(title=title, summary=summary)
        if not keep_summary:
            localized['summary_source'] = item.get('summary')
        return {**projection, 'body': '', 'blocks': [], 'summary': item['summary'] if translated_summary else summary,
                'lang': web_language(item), 'translated': True, 'translation': localized}
    if source is not None and not native_article:
        body, blocks = _translated_body(item, tr, title, summary) if source == 'article' else ('', [])
        if not body:
            return None
        if proper_title_echo:
            title = compose_proper_web_title(item['title'], summary=summary, body=body, blocks=blocks)
            if not public_text(title):
                return None
        localized = {key: tr[key] for key in ('engine', 'label') if key in tr}
        localized.update(title=title, summary=summary, body=body)
        if blocks:
            localized['blocks'] = blocks
        if not keep_summary and translated_summary:
            localized['summary_source'] = item.get('summary')
        return {**projection, 'body': '', 'blocks': [], 'summary': item['summary'] if translated_summary else summary,
                'lang': web_language(item), 'translated': True, 'translation': localized}

    if not keep_summary and not translated_summary:
        return None
    if proper_title_echo:
        title = compose_proper_web_title(item['title'], summary=summary)
        if not public_text(title):
            return None
    blocks = _verified_article_blocks(item) if native_article and native_prose else []
    if zh_hint and blocks:
        blocks = [
            {k: v for k, v in b.items() if not (k == 'alt' and not _public_optional(v))}
            if isinstance(b, dict) and b.get('type') == 'img' else b
            for b in blocks
        ]
        projection['blocks'] = blocks
    pending = not blocks and any(isinstance(text, str) and _NON_SPACE.search(text) for text in texts)
    if item.get('blocks') and not blocks:
        projection['blocks'] = []
    if pending:
        projection.update(body='', blocks=[], web_body_pending=True)
    if keep_title and keep_summary:
        return {**projection, 'translated': False, 'translation': None} if item.get('translated') else projection
    localized = {key: tr[key] for key in ('engine', 'label') if key in tr}
    localized.update(title=title,
                     summary=(item.get('summary') or '') if keep_summary else tr['summary'])
    if not keep_summary:
        localized['summary_source'] = item.get('summary')
    if pending:
        localized['body_pending'] = True
        projection['web_body_pending'] = True
    return {**projection, 'lang': web_language(item), 'translated': True, 'translation': localized}


# Liberty Street's own footer: heading, one citation line ending in its DOI, then the "BibTeX: View" link.
# The heading may be translated; the other two lines must match the publisher's format exactly.
_LIBERTY_CITATION = re.compile(
    r'(?:^|\n)[ \t]*(?:How to cite this post|如何引用[^\n。：:]{1,8})[ \t]*[:：]?[ \t]*\n\s*'
    r'[^\n“”]{1,300}“[^\n“”]{1,300}”[ \t]*Federal Reserve Bank of New York[ \t]+Liberty Street Economics,[ \t]*'
    r'[A-Z][a-z]+ \d{1,2}, \d{4},[ \t]*https://doi\.org/10\.59576/lse\.\d{8}[a-z]?[ \t]*\n\s*'
    r'BibTeX:[ \t]*View[ \t]*\|?[ \t]*(?=\n|\Z)')


def strip_liberty_citation(text):
    """Drop the Liberty Street "How to cite" footer from source or translated text; otherwise return it unchanged."""
    if not isinstance(text, str) or 'BibTeX:' not in text:
        return text
    cleaned, count = _LIBERTY_CITATION.subn('', text)
    return re.sub(r'\n{3,}', '\n\n', cleaned).strip() if count else text


_FENCED_CODE = re.compile(r'(?m)^[ \t]*```[^\n]*\n[\s\S]*?^[ \t]*```[ \t]*$')
_INLINE_CODE = re.compile(r'`[^`\n]+`')
_EMAIL = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+')
_TAG_OR_HANDLE = re.compile(r'(?<![A-Za-z0-9_])[#@][A-Za-z0-9_][A-Za-z0-9_+-]*…*')
_CLIPPED_URL = re.compile(rf'(?:^|[{_GATE_SPACE}:：\-~])(?:https?://[^{_GATE_SPACE}]*|https?|htt|ht|h)…+$')
_CITATION = re.compile(r'\b[A-Z][A-Za-zÀ-ÖØ-öø-ÿ-]*,?\s+et\s+al\.?(?:\s+\d{4})?')
_DOMAIN_TLD = (
    r'(?:com|org|net|io|ai|dev|app|co|tv|gg|xyz|edu|gov|info|biz|tech|cloud|sh|ly|cc|im|vc|fm|'
    r'news|blog|site|page|tools|run|pro|pub|cn|uk|de|jp|fr|ca|au|hk|tw|sg|eu|ch|nl|se|kr|google)'
)
_BARE_DOMAIN = re.compile(
    rf'(?<![A-Za-z0-9_@.-])(?:'
    rf'(?:[A-Za-z0-9](?:[A-Za-z0-9-]{{0,61}}[A-Za-z0-9])?\.)+{_DOMAIN_TLD}(?:\.[A-Za-z]{{2}})?'
    rf'|(?:t\.me|youtu\.be|notion\.so)'
    rf')(?:/[^{_GATE_SPACE}《》「」“”‘’，。、；：！？（）【】<>]*)?(?![A-Za-z0-9])',
    re.I,
)
_FILE_EXT = (
    r'(?:py|js|ts|tsx|jsx|mjs|cjs|go|rs|java|cpp|hpp|c|h|rb|php|sh|zsh|bash|'
    r'json|yaml|yml|toml|ini|cfg|conf|md|txt|csv|sql|html|css|scss|xml|svg|png|jpg|jpeg|webp|pdf|lock|plist)'
)
_PATH_TOKEN = re.compile(
    rf'(?<![A-Za-z0-9_.-])(?:'
    rf'(?:~|\.\.?)/[A-Za-z0-9._~@+-]+(?:/[A-Za-z0-9._~@+-]*)*'
    rf'|/[A-Za-z0-9._~@+-]+(?:/[A-Za-z0-9._~@+-]+)+'
    rf'|[A-Za-z]:\\(?:[^{_GATE_SPACE}\\]+\\)*[^{_GATE_SPACE}\\]+'
    rf'|[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+){{2,}}'
    rf'|[A-Za-z0-9._-]+/[A-Za-z0-9._-]+\.{_FILE_EXT}\b'
    rf')'
)
_CODE_TOKEN = re.compile(
    rf'\b[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+\(\)|\b[A-Za-z0-9_-]+\.{_FILE_EXT}\b',
    re.I,
)
_MODEL_CODE = re.compile(r'(?<![A-Za-z])[A-Za-z]\d+[A-Za-z0-9-]*|\b\d+[A-Za-z]\b')
_VERSION_NUM = re.compile(r'(?<![A-Za-z])v?\d+(?:\.\d+)+[A-Za-z0-9-]*\b', re.I)
_ATTR_PREFIX = re.compile(r'^\s*(?:[—–\-|•·(\[]\s*)?(?:via|from|by|source|credit|author)\s*[:：]?\s+', re.I)
_END_ABBREV = re.compile(r'\b(?:Inc|Ltd|Corp|Co|Jr|Sr|Dr|Mr|Ms|U\.S|U\.K)\.$')
_INLINE_SENTENCE_SPLIT = re.compile(r'[。！？；]+')
_BRACKET_GROUP = re.compile(r'[（(\[【《「『]([^）)\]】》」』]+)[）)\]】》」』]')
_ALPHA_TOKEN = re.compile(r'[A-Za-zÀ-ÖØ-öø-ÿ]{2,}(?:-[A-Za-zÀ-ÖØ-öø-ÿ]{2,})*')
_LATIN_RUN = re.compile(
    rf'[A-Za-zÀ-ÖØ-öø-ÿ]{{2,}}(?:-[A-Za-zÀ-ÖØ-öø-ÿ]{{2,}})*'
    rf'(?:[{_GATE_SPACE},]+[A-Za-zÀ-ÖØ-öø-ÿ]{{2,}}(?:-[A-Za-zÀ-ÖØ-öø-ÿ]{{2,}})*)+'
)
_EN_PUNCT_CLAUSE = re.compile(rf'([A-Za-zÀ-ÖØ-öø-ÿ]+(?:[{_GATE_SPACE}]+[A-Za-zÀ-ÖØ-öø-ÿ]+)*)\s*[!?]')
_CONTRACTION = re.compile(r"\b[A-Za-z]+(?:'|’)(?:s|t|re|ve|ll|m|d)\b", re.I)
_EN_CLAUSE_WORDS = frozenset({
    'is', 'are', 'was', 'were', 'be', 'been', 'being',
    'have', 'has', 'had', 'do', 'does', 'did', 'will', 'would', 'should', 'could', 'can', 'cannot',
    'this', 'that', 'these', 'those', 'they', 'them', 'their', 'we', 'our', 'you', 'your',
    'please', 'try', 'again', 'keep', 'stop', 'read', 'click', 'subscribe', 'thank', 'thanks',
    'hello', 'welcome', 'sorry', 'stayed', 'review', 'previous', 'draft', 'sentence', 'english',
})
_TITLE_FORBIDDEN_WORDS = frozenset({
    'please', 'try', 'again', 'keep', 'stop', 'click', 'subscribe', 'thank', 'thanks',
    'hello', 'welcome', 'sorry', 'stayed', 'review', 'previous', 'draft', 'sentence',
    'english', 'untranslated', 'paragraph', 'remained', 'headline', 'summary', 'coming', 'soon',
})
_EN_FUNCTION_WORDS = frozenset({
    'a', 'an', 'the', 'this', 'that', 'these', 'those', 'some', 'any', 'every', 'each',
    'many', 'much', 'most', 'more', 'few', 'several', 'all', 'both', 'no', 'another', 'other', 'such',
    'i', 'you', 'he', 'she', 'it', 'we', 'they', 'me', 'him', 'her', 'us', 'them',
    'my', 'your', 'his', 'its', 'our', 'their', 'myself', 'yourself', 'itself', 'ourselves', 'themselves',
    'who', 'whom', 'whose', 'which', 'what', 'there', 'here',
    'is', 'are', 'was', 'were', 'be', 'been', 'being', 'am',
    'have', 'has', 'had', 'do', 'does', 'did',
    'will', 'would', 'shall', 'should', 'can', 'could', 'may', 'might', 'must', 'cannot',
    'in', 'on', 'at', 'to', 'for', 'of', 'with', 'by', 'from', 'as', 'into', 'about', 'through',
    'during', 'before', 'after', 'above', 'below', 'between', 'under', 'over', 'against',
    'without', 'within', 'across', 'around', 'among', 'until', 'since', 'while', 'when', 'where', 'why', 'how',
    'and', 'or', 'but', 'nor', 'so', 'yet', 'if', 'then', 'than', 'because', 'although', 'though', 'unless', 'whether',
    'not', 'also', 'just', 'only', 'very', 'still', 'already', 'even', 'now', 'always', 'never', 'often', 'again',
    'please', 'try', 'keep', 'stop', 'read', 'click', 'subscribe', 'thank', 'thanks',
    'hello', 'welcome', 'sorry', 'make', 'take', 'give', 'get', 'let', 'see', 'use', 'run',
    'check', 'review', 'follow', 'learn', 'watch', 'listen', 'join', 'share', 'update', 'coming', 'soon',
})
_TITLE_CONNECTORS = frozenset({'of', 'the', 'and', 'for', 'in', 'on', 'at', 'to', 'with', 'by', 'from', 'a', 'an', 'or', 'vs'})
_UNAMBIGUOUS_CLI_CMDS = frozenset({
    'npm', 'npx', 'pnpm', 'yarn', 'bun', 'bunx', 'deno', 'node',
    'pip', 'pip3', 'pipx', 'uv', 'uvx', 'poetry', 'pdm', 'conda', 'mamba', 'python', 'python3', 'pytest', 'ruff', 'mypy',
    'brew', 'apt', 'apt-get', 'yum', 'dnf', 'pacman', 'apk', 'winget', 'choco', 'scoop', 'nix', 'mise', 'asdf', 'fnm', 'nvm',
    'cargo', 'rustup', 'rustc', 'gem', 'composer', 'dotnet', 'mvn', 'gradle', 'xcodebuild', 'flutter', 'dart', 'zig', 'cmake', 'ninja', 'gcc', 'clang',
    'git', 'gh', 'docker', 'docker-compose', 'podman', 'kubectl', 'helm', 'terraform', 'ansible', 'vagrant', 'flyctl', 'vercel', 'wrangler', 'supabase', 'aws', 'gcloud', 'az',
    'ollama', 'vllm', 'llama-server', 'llama-cli', 'ffmpeg', 'ffprobe', 'yt-dlp', 'sqlite3', 'psql', 'mysql', 'redis-cli', 'mongosh',
    'curl', 'wget', 'ssh', 'scp', 'rsync', 'tar', 'unzip', 'gzip', 'chmod', 'chown', 'mkdir', 'rm', 'cp', 'mv', 'ln', 'ls', 'cd', 'pwd',
    'grep', 'rg', 'fd', 'sed', 'awk', 'xargs', 'jq', 'yq', 'systemctl', 'launchctl', 'crontab', 'tmux', 'nvim', 'pbcopy', 'pbpaste',
    'sudo', 'sh', 'bash', 'zsh',
})
_AMBIGUOUS_CLI_CMDS = frozenset({
    'go', 'make', 'find', 'open', 'code', 'cat', 'head', 'tail', 'echo', 'export', 'source', 'env', 'kill', 'ps', 'top', 'zip', 'tee', 'alias', 'claude', 'codex',
})
_AMBIGUOUS_CLI_SUBCMDS = {
    'go': frozenset({'run', 'build', 'test', 'get', 'mod', 'install', 'fmt', 'vet', 'doc', 'env', 'version'}),
    'make': frozenset({'all', 'build', 'test', 'install', 'clean', 'dev', 'run', 'check', 'lint', 'dist', 'release'}),
    'claude': frozenset({'mcp', 'config', 'doctor', 'update', 'install', 'login', 'logout', 'code'}),
    'codex': frozenset({'exec', 'login', 'logout', 'mcp', 'resume', 'apply', 'review'}),
}
_SHELL_PROMPT = re.compile(r'^\s*(?:[$%>]|>>>)\s+')
_ENV_ASSIGN = re.compile(r'^(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+)+')
_CLI_SYNTAX = re.compile(
    r'(?:^|\s)--?[A-Za-z0-9]|\|\||&&|\s\|\s|>>?|[A-Za-z_][A-Za-z0-9_]*=\S+|(?:^|\s)(?:\.\.?/|~/|/)[A-Za-z0-9._-]+'
)
_INLINE_CLI_TOOLS = (
    r'npm|npx|pnpm|yarn|bun|bunx|deno|pip|pip3|pipx|uv|uvx|poetry|conda|brew|apt-get|apt|cargo|rustup|'
    r'docker-compose|docker|git|gh|kubectl|helm|ollama|vllm|curl|wget|python3|python|node'
)
_INLINE_CLI_STOP = (
    r'npm|npx|pnpm|yarn|bun|bunx|deno|pip|pip3|pipx|uv|uvx|poetry|conda|brew|apt-get|apt|cargo|rustup|'
    r'docker-compose|docker|git|gh|kubectl|helm|ollama|vllm|curl|wget|python3|python|node|'
    r'via|from|by|source|is|are|was|were|be|been|have|has|had|the|this|that|these|those|which|while|because|and|or|but'
)
_INLINE_CLI_VERBS = (
    r'install|uninstall|add|remove|update|upgrade|init|create|run|start|build|test|dev|exec|check|lint|sync|'
    r'compose|up|down|ps|logs|pull|push|clone|checkout|commit|status|diff|merge|rebase|fetch|branch|tag|stash|reset|'
    r'get|apply|delete|describe|list|search|info|version|serve|launch|deploy|login|logout|config|doctor|venv|pip|x'
)
_INLINE_CLI_ARG = rf'(?:--?[A-Za-z0-9_=-]+|(?!(?:{_INLINE_CLI_STOP})\b)[A-Za-z0-9_@./:+-]+)'
_INLINE_CLI_CMD = re.compile(
    rf'(?:(?<=^)|(?<=[{_GATE_SPACE}：:（(「『]))'
    rf'(?:sudo[{_GATE_SPACE}]+)?'
    rf'(?:{_INLINE_CLI_TOOLS})'
    rf'[{_GATE_SPACE}]+(?:--?[A-Za-z0-9_=-]+|(?:{_INLINE_CLI_VERBS})\b)'
    rf'(?:[{_GATE_SPACE}]+{_INLINE_CLI_ARG}){{0,5}}'
    rf'(?=$|[{_GATE_SPACE}，。、；：！？）)」』])'
)
_LIST_SPLIT = re.compile(r'\s*(?:,|/|·|•|\||;|、|&)\s*')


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


def _strip_non_prose(text):
    plain = _FENCED_CODE.sub('\n', text)
    plain = _INLINE_CODE.sub(' ', plain)
    plain = _URL.sub(' ', plain)
    plain = _EMAIL.sub(' ', plain)
    plain = _TAG_OR_HANDLE.sub(' ', plain)
    plain = _CLIPPED_URL.sub('', plain)
    plain = _BARE_DOMAIN.sub(' ', plain)
    plain = _PATH_TOKEN.sub(' ', plain)
    plain = _CITATION.sub(' ', plain)
    plain = _CODE_TOKEN.sub(' ', plain)
    plain = _VERSION_NUM.sub(' ', plain)
    plain = _MODEL_CODE.sub(' ', plain)
    return plain


def _is_command_or_code_line(raw_line):
    """Allow shell/package-manager commands and literal code lines without exempting capitalized English prose."""
    if not isinstance(raw_line, str):
        return False
    s = raw_line.strip()
    if not s or _HAN.search(s):
        return False
    if s.startswith('```'):
        return True
    if re.fullmatch(r'(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*=\S+', s):
        return True
    prompted = bool(_SHELL_PROMPT.match(s))
    body = _SHELL_PROMPT.sub('', s)
    body = _ENV_ASSIGN.sub('', body)
    if body.startswith('sudo '):
        body = body[5:].lstrip()
    tokens = body.split()
    if not tokens:
        return False
    cmd = tokens[0]
    prose_check = _URL.sub(' ', _BARE_DOMAIN.sub(' ', _PATH_TOKEN.sub(' ', _CODE_TOKEN.sub(' ', body))))
    ends_sentence = bool(re.search(r'[A-Za-z]{2,}[.!?]["”’)\]]*\s*$', prose_check.strip()))
    if cmd in _UNAMBIGUOUS_CLI_CMDS:
        if ends_sentence and not _CLI_SYNTAX.search(body):
            lower_rest = [w.casefold() for w in _LATIN_WORD.findall(prose_check)[1:]]
            if any(w in _EN_CLAUSE_WORDS for w in lower_rest):
                return False
        return True
    if cmd in _AMBIGUOUS_CLI_CMDS:
        if ends_sentence and not _CLI_SYNTAX.search(body):
            return False
        if prompted and len(tokens) >= 2:
            return True
        if _CLI_SYNTAX.search(body):
            return True
        if len(tokens) >= 2 and tokens[1] in _AMBIGUOUS_CLI_SUBCMDS.get(cmd, ()):
            return True
        return False
    if re.match(r'^(?:\.\.?/|~/|/)[A-Za-z0-9._/-]+', cmd):
        return True
    if re.match(
        r'^(?:import\s+.+\s+from\s+|from\s+[A-Za-z0-9_.]+\s+import\s+|def\s+[A-Za-z_][A-Za-z0-9_]*\s*\(|'
        r'async\s+def\s+|class\s+[A-Za-z_][A-Za-z0-9_]*[\s(:]|(?:const|let|var)\s+[A-Za-z_$][A-Za-z0-9_$]*\s*=|'
        r'function\s+[A-Za-z_$][A-Za-z0-9_$]*\s*\()',
        s,
    ):
        return True
    if re.search(r'=>|===|!==|::|</[A-Za-z][^>]*>|\{\s*"[^"]+"\s*:', s) and not ends_sentence:
        return True
    if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\([^)]*\);?', s):
        return True
    return False


def is_proper_list(text):
    """Allow comma/separator lists of proper nouns or technical names (e.g. OpenAI, Anthropic, Google)."""
    if not isinstance(text, str) or not text.strip() or _HAN.search(text):
        return False
    stripped = re.sub(r'^\s*(?:[-*•·]|\d+[.)])\s+', '', text.strip())
    if not re.search(r'[,/·•|;、&]', stripped):
        return False
    cleaned = _END_ABBREV.sub('', _strip_non_prose(stripped)).strip()
    if re.search(r'[.!?]$', cleaned):
        return False
    parts = [p.strip(' ()[]') for p in _LIST_SPLIT.split(stripped)]
    parts = [p for p in parts if p]
    if len(parts) < 2:
        return False
    upper_items = 0
    for part in parts:
        part_clean = _END_ABBREV.sub('', _strip_non_prose(part)).strip()
        if not part_clean:
            upper_items += 1
            continue
        if any(ch in part_clean for ch in '.!?'):
            return False
        words = _LATIN_WORD.findall(part_clean)
        if not words:
            continue
        if len(words) > 4:
            return False
        if any(w.casefold() in _TITLE_FORBIDDEN_WORDS for w in words):
            return False
        if len(words) == 1:
            if words[0].casefold() in _EN_FUNCTION_WORDS:
                return False
            if _has_upper(words[0]):
                upper_items += 1
        else:
            if any(w.casefold() in _EN_CLAUSE_WORDS for w in words):
                return False
            if not any(_has_upper(w) for w in words):
                return False
            if len(words) >= 3 and not all(_has_upper(w) or w.casefold() in _TITLE_CONNECTORS for w in words):
                return False
            upper_items += 1
    return upper_items * 2 >= len(parts) or all(len(_LATIN_WORD.findall(_strip_non_prose(p))) <= 1 for p in parts)


def is_short_proper_title(title):
    """Allow short brand/product/tool/work names (e.g. Claude Code 2.0, Attention Is All You Need)."""
    if not isinstance(title, str) or not title.strip():
        return False
    stripped = title.strip()
    if _HAN.search(stripped):
        return False
    if _REPO.fullmatch(stripped):
        return True
    plain = _strip_non_prose(stripped).strip()
    if not plain:
        return False
    cleaned = _END_ABBREV.sub('', plain).strip()
    if any(ch in cleaned for ch in '.!?;,'):
        return False
    words = _LATIN_WORD.findall(cleaned)
    if not (1 <= len(words) <= 5):
        return False
    if any(word.casefold() in _TITLE_FORBIDDEN_WORDS for word in words):
        return False
    if len(words) == 1:
        return words[0].casefold() not in _EN_FUNCTION_WORDS
    if len(words) == 2:
        if any(word.casefold() in _EN_CLAUSE_WORDS for word in words):
            return False
        return any(_has_upper(word) for word in words)
    if words[-1].casefold() in _TITLE_CONNECTORS:
        return False
    return (
        _has_upper(words[0])
        and _has_upper(words[-1])
        and all(_has_upper(word) or word in _TITLE_CONNECTORS for word in words)
    )


_WEB_TITLE_HEADLINE_VERBS = frozenset({
    'launches', 'launch', 'launched', 'announces', 'announce', 'announced',
    'introduces', 'introduce', 'introduced', 'releases', 'release', 'released',
    'unveils', 'unveil', 'unveiled', 'reveals', 'reveal', 'revealed',
    'builds', 'build', 'built', 'ships', 'ship', 'shipped',
    'updates', 'updated', 'acquires', 'acquired', 'raises', 'raised',
    'beats', 'wins', 'won', 'says', 'said', 'warns', 'warned',
    'reports', 'reported', 'cuts', 'drops', 'dropped', 'falls', 'fall',
    'sues', 'sued', 'bans', 'banned', 'fired', 'fires',
    'how', 'why', 'what', 'when', 'where', 'who',
})
_HYPHEN_IDENT_RE = re.compile(r'^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+$')
_SENTENCE_BREAK_RE = re.compile(r'[。！？；\n]+')


def _is_strong_proper_token(token):
    """Return True when a token carries a strong proper-name/model identifier signal
    (alphanumeric code like K2/Qwen3, dotted version like 2.0, hyphenated identifier like GLM-5V-Turbo,
    or internal mixed-case like DeepSeek/OpenAI/ChatGPT; excludes bare integers and ALL-CAPS shouting)."""
    tok = token.strip('()[]{}')
    if not tok or not tok.isascii():
        return False
    has_alpha = any(ch.isalpha() for ch in tok)
    has_digit = any(ch.isdigit() for ch in tok)
    if has_alpha and has_digit:
        return True
    if has_digit and _VERSION_NUM.fullmatch(tok):
        return True
    if '-' in tok and _HYPHEN_IDENT_RE.fullmatch(tok) and has_alpha:
        return True
    if has_alpha and any('a' <= ch <= 'z' for ch in tok) and any('A' <= ch <= 'Z' for ch in tok[1:]):
        return True
    return False


def is_short_proper_web_title(title):
    """Short brand/model proper title for web news (e.g. Kimi K2, GLM-5V-Turbo, Qwen3-Max, DeepSeek).

    Requires 1-3 tokens with at least one structural proper-identifier signal (alphanumeric token, dotted version,
    hyphenated identifier, or internal mixed-case brand token) so ordinary English short headlines
    (e.g. Breaking News Today, Stocks Fall Sharply, Elon Musk Fired, Market Update, Big News, War In Ukraine)
    are never misclassified.
    """
    if not is_short_proper_title(title):
        return False
    stripped = title.strip()
    raw_tokens = stripped.split()
    if not (1 <= len(raw_tokens) <= 3):
        return False
    if not any(_is_strong_proper_token(tok) for tok in raw_tokens):
        return False
    words = _LATIN_WORD.findall(stripped)
    if not words or len(words) > 5:
        return False
    if any(w.casefold() in _EN_CLAUSE_WORDS or w.casefold() in _WEB_TITLE_HEADLINE_VERBS for w in words):
        return False
    return True


def is_proper_title_echo(orig_title, translated_title):
    """Return True when orig_title is a short proper web title and translated_title echoes it unchanged."""
    if not isinstance(orig_title, str) or not isinstance(translated_title, str):
        return False
    orig = orig_title.strip()
    tr = translated_title.strip()
    if not orig or not tr or orig.casefold() != tr.casefold():
        return False
    return is_short_proper_web_title(orig)


def _extract_zh_lead_sentence(text, limit=48):
    """Extract a concise Chinese first sentence/clause suitable for title composition."""
    if not isinstance(text, str) or not text.strip():
        return ''
    cleaned = _FENCED_CODE.sub('\n', text)
    for raw_part in _SENTENCE_BREAK_RE.split(cleaned):
        part = _GATE_SPACE_RE.sub(' ', raw_part).strip(' \t\r\n·•-—–:：|()[]（）【】')
        if not part or not _HAN.search(part):
            continue
        if len(part) > limit:
            cut = part[:limit]
            clause_idx = max(cut.rfind('，'), cut.rfind('、'), cut.rfind('：'), cut.rfind(','))
            if clause_idx >= 12:
                part = cut[:clause_idx].rstrip(' ，、：,')
            else:
                while (len(cut) > 12 and cut[-1].isascii() and cut[-1].isalnum()
                       and part[len(cut)].isascii() and part[len(cut)].isalnum()):
                    cut = cut[:-1]
                part = cut.rstrip(' ，、：,-/') + '…'
        if public_text(part):
            return part
    return ''


def compose_proper_web_title(orig_title, *, summary='', body='', blocks=None, limit=48):
    """Compose '<orig_title> · <first Chinese sentence>' for short proper web titles (reusing _repo_title pattern)."""
    if not is_short_proper_web_title(orig_title):
        return ''
    prefix = orig_title.strip()
    candidates = [summary]
    if isinstance(blocks, list):
        for block in blocks:
            if not isinstance(block, dict):
                continue
            btype = block.get('type')
            if btype in ('p', 'h', 'quote') and isinstance(block.get('text'), str):
                candidates.append(block['text'])
            elif btype in ('ul', 'ol') and isinstance(block.get('items'), list):
                candidates.extend(t for t in block['items'] if isinstance(t, str))
    if isinstance(body, str) and body:
        candidates.append(body)
    for cand in candidates:
        lead = _extract_zh_lead_sentence(cand, limit=limit)
        if not lead:
            continue
        composed = f'{prefix} · {lead}'
        if public_text(composed):
            return composed
    return ''


def _is_short_attribution_line(raw_line):
    if not isinstance(raw_line, str):
        return False
    stripped = raw_line.strip()
    if not _ATTR_PREFIX.match(stripped):
        return False
    rest = _ATTR_PREFIX.sub('', stripped).strip(' )]}.,;:')
    if not rest:
        return False
    rest_clean = _strip_non_prose(rest).strip(' )]}.,;:')
    if not rest_clean:
        return True
    cleaned = _END_ABBREV.sub('', rest_clean).strip()
    if any(ch in cleaned for ch in '.!?;,'):
        return False
    words = _LATIN_WORD.findall(cleaned)
    return 1 <= len(words) <= 5 and not any(word.casefold() in _EN_CLAUSE_WORDS for word in words)


def _is_allowed_non_han_line(raw_line):
    if _is_command_or_code_line(raw_line):
        return True
    if _is_short_attribution_line(raw_line):
        return True
    if is_proper_list(raw_line):
        return True
    if is_short_proper_title(raw_line):
        return True
    stripped = _strip_non_prose(raw_line).strip()
    return not _LATIN_WORD.search(stripped)


def _looks_like_english_sentence(raw_line):
    """Return True only when a non-Han line exhibits English sentence structure rather than labels/code/metadata."""
    if not isinstance(raw_line, str) or not raw_line.strip():
        return False
    clean = _strip_non_prose(raw_line)
    words = _LATIN_WORD.findall(clean)
    alpha_words = [w for w in words if len(w) >= 2 or w.lower() in ('a', 'i')]
    if not alpha_words:
        return False
    lower_words = [w.casefold() for w in alpha_words]
    func_count = sum(1 for w in lower_words if w in _EN_FUNCTION_WORDS)
    has_clause = any(w in _EN_CLAUSE_WORDS or w in _TITLE_FORBIDDEN_WORDS for w in lower_words)
    has_contraction = bool(_CONTRACTION.search(clean))
    stripped_abbrev = _END_ABBREV.sub('', clean).strip()
    has_sentence_punct = bool(re.search(r'[A-Za-z][.!?]["”’)\]]*\s*$', stripped_abbrev))
    lowercase_count = sum(1 for w in alpha_words if w.islower())

    if len(alpha_words) == 1:
        return bool(re.search(r'[A-Za-z]!\s*$', stripped_abbrev)) and has_clause
    if len(alpha_words) <= 3:
        if has_sentence_punct and (has_clause or func_count >= 1 or has_contraction or lowercase_count >= 1):
            return True
        return has_contraction and func_count >= 1
    if len(alpha_words) <= 5:
        if has_clause or has_contraction or func_count >= 2:
            return True
        if func_count >= 1 and (has_sentence_punct or lowercase_count >= 2):
            return True
        return has_sentence_punct and lowercase_count >= 2
    return func_count >= 1 or has_clause or has_contraction or lowercase_count >= 3 or has_sentence_punct


_GATE_SPACE_RE = re.compile(rf'[{_GATE_SPACE}]+')
_NATIVE_TICKER_RE = re.compile(r'^[A-Z]{2,4}$')
_NATIVE_PASSTHROUGH_TERMS = frozenset({
    'i bond',
    'i bonds',
    'i-bond',
    'i-bonds',
    'series i',
    'series i bond',
    'series i bonds',
    'series ee',
    's&p 500',
    's&p500',
    '401(k)',
    '403(b)',
    '457(b)',
    'roth ira',
    'traditional ira',
    'ira',
    'hsa',
    'fsa',
    'cd',
    'cds',
    'etf',
    'etfs',
    'reit',
    'reits',
    't-bill',
    't-bills',
    'n/a',
    'tbd',
    'apy',
    'apr',
    'ytd',
    'yoy',
    'mom',
    'cpi',
    'pce',
    'gdp',
    'fed',
})


def _is_native_passthrough_block(text):
    """Allow only standalone non-alphabetic cells, explicit finance terms, or single 2-4 letter uppercase tickers."""
    if not isinstance(text, str):
        return False
    stripped_url = _URL.sub('', text)
    normalized = _GATE_SPACE_RE.sub(' ', stripped_url).strip()
    if not normalized:
        return False
    if not any(ch.isalpha() for ch in normalized):
        return any(ch.isdigit() or unicodedata.category(ch)[0] in ('N', 'P', 'S') for ch in normalized)
    if len(stripped_url.splitlines()) > 1 or not normalized.isascii():
        return False
    if normalized.casefold() in _NATIVE_PASSTHROUGH_TERMS:
        return True
    return bool(_NATIVE_TICKER_RE.fullmatch(normalized))


def _clean_public_line(raw_line):
    line = _URL.sub(' / ', raw_line)
    line = _EMAIL.sub(' / ', line)
    line = _TAG_OR_HANDLE.sub(' ', line)
    line = _CLIPPED_URL.sub('', line)
    line = _BARE_DOMAIN.sub(' / ', line)
    line = _PATH_TOKEN.sub(' / ', line)
    line = _CITATION.sub(' / ', line)
    return line


def _is_allowed_latin_run(run):
    if ',' in run:
        return is_proper_list(run)
    return _is_proper_phrase(_ALPHA_TOKEN.findall(run)) or is_short_proper_title(run) or _is_short_attribution_line(run)


def public_text(text):
    """Fail closed on English sentences and untranslated prose, while allowing commands/code/domains/proper lists/titles."""
    if not isinstance(text, str):
        return False
    no_code = _FENCED_CODE.sub('\n', text)
    no_code = _INLINE_CODE.sub(' / ', no_code)
    raw_lines = no_code.split('\n')
    cleaned_lines = [_clean_public_line(raw_line) for raw_line in raw_lines]
    if not any(_HAN.search(line) for line in cleaned_lines):
        return False
    for raw_line, line in zip(raw_lines, cleaned_lines):
        han_chars = _HAN.findall(line)
        if not han_chars:
            if _LATIN_WORD.search(line):
                if _is_allowed_non_han_line(raw_line) or not _looks_like_english_sentence(raw_line):
                    continue
                return False
            continue
        line_no_cmd = _INLINE_CLI_CMD.sub(' / ', line)
        line_clean = _MODEL_CODE.sub(' / ', _VERSION_NUM.sub(' / ', _CODE_TOKEN.sub(' / ', line_no_cmd)))
        for seg in _INLINE_SENTENCE_SPLIT.split(line_no_cmd):
            seg_s = seg.strip()
            if not seg_s or not _LATIN_WORD.search(seg_s) or _HAN.search(seg_s):
                continue
            match = re.fullmatch(r'[（(]([^）)]+)[）)]', seg_s)
            if match and not any(ch in match.group(1) for ch in '!?'):
                inner_raw = re.sub(r'^feat\.\s*', '', match.group(1).strip(), flags=re.I)
                inner = _MODEL_CODE.sub(' ', _VERSION_NUM.sub(' ', inner_raw))
                words = _ALPHA_TOKEN.findall(inner)
                if words and (_is_proper_phrase(words) or is_short_proper_title(inner_raw) or is_proper_list(inner_raw)):
                    continue
            if _is_allowed_non_han_line(seg_s):
                continue
            return False
        for match in _BRACKET_GROUP.finditer(line_no_cmd):
            inner = match.group(1)
            if _LATIN_WORD.search(inner) and not _HAN.search(inner):
                stripped = inner.strip()
                if any(ch in stripped for ch in '!?') or (
                        stripped.endswith('.') and not _END_ABBREV.search(stripped)):
                    return False
                inner_raw = re.sub(r'^feat\.\s*', '', stripped, flags=re.I)
                inner_clean = _MODEL_CODE.sub(' ', _VERSION_NUM.sub(' ', inner_raw))
                words = _ALPHA_TOKEN.findall(inner_clean)
                if words and not (_is_proper_phrase(words) or is_short_proper_title(inner_raw) or is_proper_list(inner_raw)):
                    return False
        for match in _LATIN_RUN.finditer(line_clean):
            if not _is_allowed_latin_run(match.group(0)):
                return False
        for match in _EN_PUNCT_CLAUSE.finditer(line_clean):
            words = _ALPHA_TOKEN.findall(match.group(1))
            if words and (any(word.casefold() in _EN_CLAUSE_WORDS for word in words) or not _is_proper_phrase(words)):
                return False
        residual = _LATIN_RUN.sub(lambda m: ' ' if _is_allowed_latin_run(m.group(0)) else m.group(0), line_clean)
        if len(_ALPHA_TOKEN.findall(residual)) > max(3, len(han_chars)) and _looks_like_english_sentence(residual):
            return False
    return True


_PRE_MIN_NON_PRE_HAN = 80
_PRE_STRICT_CODE_SYMBOL_RE = re.compile(
    r'[={}\\`]|=>|->|::|&&|\|\||!=|==|<=|>=|</|/>|<[A-Za-z/!?][^>]*>|\$\(|\$\{|\[[^\]]*["\'=:,]|\]\s*[,;:=)]'
)
_PRE_CODE_KW_RE = re.compile(
    r'^\s*(?:import|from|def|async\s+def|class|return|yield|raise|await|const|let|var|function|export|'
    r'package|struct|enum|type|interface|pub|fn|SELECT|INSERT|UPDATE|DELETE|CREATE)\b'
)
_PRE_COMMENT_PREFIX_RE = re.compile(r'^\s*(?:#+|//|/\*|\*|--)\s*')
_PRE_IDENT_RE = re.compile(
    r'\b(?:[a-z][a-z0-9]*_[a-z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]*|[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*\(?)\b'
)
_PRE_CALL_RE = re.compile(r'\b[A-Za-z_][A-Za-z0-9_]*\([^()\n]*\)')
_PRE_JSON_KV_RE = re.compile(r'^\s*"[^"\n]{1,80}"\s*:')
_PRE_FENCE_LINE_RE = re.compile(r'(?m)^[ \t]*```')


def blocks_gate_text(blocks):
    """Gate-only text projection: fence <pre> blocks while keeping all other blocks identical to blocks_text."""
    out = []
    for b in blocks or []:
        if not isinstance(b, dict):
            continue
        btype = b.get('type')
        if btype == 'pre':
            out.append(f"```\n{b.get('text', '')}\n```")
        elif btype in ('p', 'h', 'quote'):
            out.append(b.get('text', ''))
        elif btype in ('ul', 'ol'):
            prefix = '• ' if btype == 'ul' else None
            out.extend((prefix if prefix is not None else f'{i}. ') + t for i, t in enumerate(b.get('items') or [], 1))
    return '\n\n'.join(out)


def _has_pre_block(blocks):
    return isinstance(blocks, list) and any(isinstance(b, dict) and b.get('type') == 'pre' for b in blocks)


_PRE_QUOTED_STR_RE = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'')


def _is_pre_code_line(line):
    if not isinstance(line, str):
        return False
    s = line.strip()
    if not s:
        return False
    if _PRE_COMMENT_PREFIX_RE.match(s) and not s.startswith('#!'):
        return False
    unquoted = _PRE_QUOTED_STR_RE.sub(' "" ', s)
    unquoted_words = _LATIN_WORD.findall(_URL.sub(' ', unquoted))
    if len(unquoted_words) >= 8 and _looks_like_english_sentence(unquoted):
        return False
    if _is_command_or_code_line(s):
        return True
    if _PRE_CODE_KW_RE.match(s) or _PRE_JSON_KV_RE.match(s):
        return True
    if _PRE_STRICT_CODE_SYMBOL_RE.search(s):
        return True
    if _CLI_SYNTAX.search(s) or _SHELL_PROMPT.match(s):
        return True
    if (_PRE_IDENT_RE.search(s) or _PRE_CALL_RE.search(s)) and not _looks_like_english_sentence(s):
        return True
    if re.fullmatch(r'[\s{}\[\](),;:"\'`]+', s):
        return True
    return False


def _is_pre_prose_line(line):
    if not isinstance(line, str):
        return False
    body = _PRE_COMMENT_PREFIX_RE.sub('', line).strip()
    if not body or _HAN.search(body):
        return False
    if _is_pre_code_line(line):
        return False
    words = _LATIN_WORD.findall(_URL.sub(' ', body))
    return len(words) >= 4 and _looks_like_english_sentence(body)


def _pre_block_ok(text):
    """Reject <pre> blocks that disguise untranslated English prose paragraphs as code."""
    if not isinstance(text, str) or not text.strip():
        return True
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(_PRE_FENCE_LINE_RE.findall(text)) >= 2:
        if any(_is_pre_prose_line(ln) for ln in lines if not _PRE_FENCE_LINE_RE.match(ln)):
            return False
    latin_words = _LATIN_WORD.findall(_URL.sub(' ', text))
    if len(latin_words) < 4:
        return True
    code_lines = sum(1 for ln in lines if _is_pre_code_line(ln))
    prose_lines = sum(1 for ln in lines if _is_pre_prose_line(ln))
    if prose_lines == 0:
        return True
    if code_lines == 0:
        return False
    if prose_lines * 2 >= len(lines):
        return False
    prose_words = sum(len(_LATIN_WORD.findall(_URL.sub(' ', ln))) for ln in lines if _is_pre_prose_line(ln))
    if prose_words >= 15 and prose_words * 5 > len(latin_words) * 3:
        return False
    return True


def blocks_public_ok(blocks):
    """Publication-aligned gate for blocks: always validate every <pre> block first (fail-closed on any ```
    or disguised English prose before calling public_text), then preserve public_text(blocks_text) or enforce
    the >=80 Han non-<pre> prose guard for fenced <pre> projection."""
    if not isinstance(blocks, list) or not blocks:
        return False
    has_pre = _has_pre_block(blocks)
    if has_pre:
        for block in blocks:
            if isinstance(block, dict) and block.get('type') == 'pre':
                pre_text = block.get('text')
                if isinstance(pre_text, str) and '```' in pre_text:
                    return False
                if not _pre_block_ok(pre_text):
                    return False
    plain = blocks_text(blocks)
    if public_text(plain):
        return True
    if not has_pre:
        return False
    non_pre_text = blocks_text([b for b in blocks if isinstance(b, dict) and b.get('type') != 'pre'])
    if not public_text(non_pre_text):
        return False
    if len(_HAN.findall(_URL.sub('', _FENCED_CODE.sub('\n', non_pre_text)))) < _PRE_MIN_NON_PRE_HAN:
        return False
    return public_text(blocks_gate_text(blocks))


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


def _prose_only_lines(text):
    """Return non-code lines excluding allowed non-Han lines and inline CLI commands, for prose-ratio checks."""
    no_code = _FENCED_CODE.sub('\n', text)
    no_code = _INLINE_CODE.sub(' ', no_code)
    kept = []
    for raw_line in no_code.splitlines():
        line = _strip_non_prose(raw_line)
        if not _HAN.search(line) and _is_allowed_non_han_line(raw_line):
            continue
        line = _INLINE_CLI_CMD.sub(' ', line)
        line = _LATIN_RUN.sub(lambda m: ' ' if _is_allowed_latin_run(m.group(0)) else m.group(0), line)
        kept.append(line)
    return '\n'.join(kept)


def has_untranslated_english(text):
    """Detect untranslated English sentences or paragraphs, while allowing commands/code/domains/attributions/proper lists/titles."""
    if not isinstance(text, str) or not text.strip():
        return False
    no_code = _FENCED_CODE.sub('\n', text)
    no_code = _INLINE_CODE.sub(' ', no_code)
    for raw_line in no_code.splitlines():
        line = _strip_non_prose(raw_line)
        words = _LATIN_WORD.findall(line)
        if not words:
            continue
        han = len(_HAN.findall(line))
        if han == 0:
            if _is_allowed_non_han_line(raw_line):
                continue
            if _looks_like_english_sentence(raw_line):
                return True
            continue
        line_no_cmd = _INLINE_CLI_CMD.sub(' ', line)
        for seg in _INLINE_SENTENCE_SPLIT.split(line_no_cmd):
            seg_s = seg.strip()
            if seg_s and not _HAN.search(seg_s) and _LATIN_WORD.search(seg_s):
                if not _is_allowed_non_han_line(seg_s) and _looks_like_english_sentence(seg_s):
                    return True
        for match in _LATIN_RUN.finditer(line_no_cmd):
            run = match.group(0)
            if (',' in run and is_proper_list(run)) or is_short_proper_title(run) or _is_short_attribution_line(run):
                continue
            run_words = _ALPHA_TOKEN.findall(run)
            if len(run_words) >= 5:
                return True
            if len(run_words) >= 4 and (',' in run or not _is_proper_phrase(run_words)):
                return True
            if ',' in run and len(run_words) >= 3 and any(word.casefold() in _EN_CLAUSE_WORDS for word in run_words):
                return True
        for match in _EN_PUNCT_CLAUSE.finditer(line_no_cmd):
            punct_words = _ALPHA_TOKEN.findall(match.group(1))
            if len(punct_words) >= 3 and (any(word.casefold() in _EN_CLAUSE_WORDS for word in punct_words)
                                          or not _is_proper_phrase(punct_words)):
                return True
        residual_text = _LATIN_RUN.sub(lambda m: ' ' if _is_allowed_latin_run(m.group(0)) else m.group(0), line_no_cmd)
        residual_words = _LATIN_WORD.findall(residual_text)
        if len(residual_words) >= 6 and sum(len(w) for w in residual_words) > han * 4 and bool(_LATIN_PROSE.search(residual_text)):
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
    prose = _prose_only_lines(text)
    prose_words = _LATIN_WORD.findall(prose)
    letters = sum(len(w) for w in prose_words)
    return len(prose_words) >= 6 and letters > han * 4 and bool(_LATIN_PROSE.search(prose))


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
    if not (is_short_proper_title(source_title) or is_proper_list(source_title)):
        return False
    prose = plain if has_text(plain) else quote_text
    if not _native_chinese_prose(prose):
        return False
    if has_text(source_summary) and not _native_chinese_prose(source_summary):
        return False
    prose_plain = _prose_only_lines(prose)
    return len(_HAN.findall(_URL.sub('', prose))) > len(_LATIN_WORD.findall(prose_plain))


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
    if _is_zh_hint_web_news(item):
        keep_body = native_body(item)
    else:
        keep_body = native_body(item) or (
            keep_summary and any(chinese_text(line) for text in (item.get('body'), *_block_texts(item.get('blocks')))
                                 if isinstance(text, str) for line in text.splitlines()))
    return not (keep_title and keep_summary and keep_body)


_GATE_HANDLE = re.compile(r'(?<![A-Za-z0-9_])@[A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_+-])?…*')
_GATE_TAG_SINGLE = re.compile(r'(?<![A-Za-z0-9_])#([A-Za-z0-9_][A-Za-z0-9_.:/+-]*)#?…*')
_GATE_WEIBO_TOPIC = re.compile(r'#([^#\n]{1,40})#')
_GATE_ID_LABEL = re.compile(
    r'\b(?:ID|UID|MID|PID)\s*[:：#]?\s*(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9][A-Za-z0-9_-]{2,}\b',
    re.I,
)
_GATE_UNIT_SPEC = re.compile(
    r'(?<![A-Za-z])(\d+(?:\.\d+)?)(?:GB|GiB|MB|MiB|KB|KiB|TB|TiB|kHz|MHz|GHz|Hz|ms|us|ns|px|fps|bps|Mbps|Gbps|tok/s|mAh)\b'
)
_GATE_ALNUM_CODE = re.compile(
    r'\b(?:[A-Za-z][A-Za-z0-9_-]*\d[A-Za-z0-9_-]*(?:\.\d+[A-Za-z0-9_-]*)*|\d+[A-Za-z][A-Za-z0-9_-]*)\b'
)
_GATE_CLI_FLAG = re.compile(
    r'(?:(?<=^)|(?<=[(\[（\s,;：:]))--[A-Za-z][A-Za-z0-9_-]*(?:=[^\s,)）\]]+)?'
    r'(?:[ \t]+(?:[A-Za-z0-9]+-[A-Za-z0-9-]+|[A-Za-z]*\d[A-Za-z0-9._~+-]*))?'
)
_GATE_CALL_EXPR = re.compile(
    r'\b[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\(([^()\n.!?]{0,60})\)'
)
_GATE_BRAND_TOKEN = re.compile(r'\b(?:[a-z]+[A-Z][A-Za-z]*|[A-Z][a-z]+[A-Z][A-Za-z]*)\b')
_GATE_STRICT_ATTR_PREFIX = re.compile(r'^\s*(?:[—–\-|•·(\[]\s*)?(?:via|source|credit|author)\s*[:：]?\s+', re.I)
_GATE_TECH_ACRONYMS = frozenset({
    'AI', 'AGI', 'LLM', 'LLMS', 'VLM', 'ML', 'DL', 'RL', 'RLHF', 'RAG', 'MCP', 'NLP', 'CV', 'OCR', 'TTS', 'ASR',
    'GPU', 'GPUS', 'CPU', 'CPUS', 'TPU', 'NPU', 'ASIC', 'FPGA', 'CUDA', 'MPS', 'ROCM', 'SXM', 'PCI', 'PCIE',
    'RAM', 'VRAM', 'SSD', 'NVME', 'HDD', 'FPS', 'HDR', 'SDR', 'OLED', 'LCD', 'USB', 'HDMI', 'WIFI', 'NFC',
    'API', 'APIS', 'SDK', 'CLI', 'GUI', 'IDE', 'OSS', 'UI', 'UX', 'OS', 'IOS', 'MACOS', 'LINUX', 'POSIX',
    'KV', 'MTP', 'OOM', 'GGUF', 'AWQ', 'GPTQ', 'LORA', 'QLORA', 'MOE', 'SFT', 'DPO', 'GRPO',
    'AAC', 'FLAC', 'WAV', 'OGG', 'SVG', 'PNG', 'JPG', 'JPEG', 'WEBP', 'PDF', 'CSV', 'TSV',
    'JSON', 'YAML', 'TOML', 'XML', 'HTML', 'CSS', 'SQL', 'HTTP', 'HTTPS', 'SSH', 'TLS', 'SSL', 'DNS', 'VPN', 'CDN',
    'AWS', 'GCP', 'NPM', 'PYPI', 'UV', 'CI', 'CD', 'PR', 'MR', 'QA', 'RFC', 'SLA', 'SLO',
    'ETF', 'IPO', 'GDP', 'CPI', 'PCE', 'YOY', 'YTD', 'APY', 'APR', 'CEO', 'CTO', 'CFO',
})
_GATE_MODEL_TIERS = frozenset({
    'Pro', 'Max', 'Ultra', 'Mini', 'Plus', 'Air', 'Studio', 'Nano', 'Lite',
    'Flash', 'Turbo', 'Spark', 'Astra', 'Neon', 'Opus', 'Sonnet', 'Haiku',
    'Codex', 'Copilot', 'Preview', 'Alpha', 'Beta', 'RC',
})
_GATE_IDENT_WITH_SEP = re.compile(r'^[A-Za-z0-9]+(?:[_/.:+-][A-Za-z0-9]+)+$')
_GATE_CODE_LINE_SYNTAX = re.compile(
    r'^(?:export\s+[A-Za-z_][A-Za-z0-9_]*=\S+|'
    r'(?:import\s+.+\s+from\s+|from\s+[A-Za-z0-9_.]+\s+import\s+|def\s+[A-Za-z_][A-Za-z0-9_]*\s*\(|'
    r'async\s+def\s+|class\s+[A-Za-z_][A-Za-z0-9_]*[\s(:]|(?:const|let|var)\s+[A-Za-z_$][A-Za-z0-9_$]*\s*=|'
    r'function\s+[A-Za-z_$][A-Za-z0-9_$]*\s*\(|(?:\.\.?/|~/|/)[A-Za-z0-9._/-]+))|'
    r'=>|===|!==|::|</[A-Za-z][^>]*>|\{\s*"[^"]+"\s*:|'
    r'^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\([^)]*\);?$'
)


def _has_non_latin_alpha(text):
    return any(ch.isalpha() and not (ch.isascii() or '\u00c0' <= ch <= '\u00ff') for ch in text)


def _is_strict_gate_id_token(token):
    """Return True only for unambiguous code/model/version/CamelCase/tech-acronym tokens (never ordinary English words)."""
    tok = token.strip('()[]{}.,;:')
    if not tok:
        return True
    if not any(ch.isalpha() for ch in tok):
        return True
    if _has_non_latin_alpha(tok):
        return False
    if any(ch.isdigit() for ch in tok):
        return bool(
            _GATE_ALNUM_CODE.fullmatch(tok)
            or _VERSION_NUM.fullmatch(tok)
            or _MODEL_CODE.fullmatch(tok)
            or _GATE_UNIT_SPEC.fullmatch(tok)
            or _GATE_IDENT_WITH_SEP.fullmatch(tok)
        )
    if _GATE_BRAND_TOKEN.fullmatch(tok):
        return True
    if tok in _GATE_TECH_ACRONYMS:
        return True
    if '_' in tok or '/' in tok or '::' in tok:
        return bool(_GATE_IDENT_WITH_SEP.fullmatch(tok))
    return False


def _is_strict_gate_entity_phrase(text):
    """Return True only when every token is a strict brand/model/version/code/acronym token (plus optional model tier)."""
    if not isinstance(text, str) or not text.strip() or _HAN.search(text):
        return False
    cleaned = text.strip()
    if any(ch in cleaned for ch in '!?,;') or re.search(r'(?<!\d)\.(?!\d)', cleaned) or _has_non_latin_alpha(cleaned):
        return False
    tokens = [tok.strip('()[]{}') for tok in cleaned.split() if tok.strip('()[]{}')]
    if not (1 <= len(tokens) <= 4):
        return False
    has_model_anchor = False
    tier_count = 0
    for tok in tokens:
        if not any(ch.isalpha() for ch in tok):
            continue
        if _is_strict_gate_id_token(tok):
            has_model_anchor = True
            continue
        if tok in _GATE_MODEL_TIERS:
            tier_count += 1
            continue
        return False
    return has_model_anchor and tier_count <= 2


def _mask_strict_weibo_topic(match):
    inner = match.group(1).strip()
    if not inner or _HAN.search(inner):
        return match.group(0)
    if _is_strict_gate_entity_phrase(inner):
        return ' '
    return match.group(0)


def _mask_strict_single_tag(match):
    body = match.group(1)
    if _is_strict_gate_id_token(body):
        return ' '
    return match.group(0)


def _mask_safe_call_expr(match):
    args = match.group(1).strip()
    if not args:
        return ' '
    if any(ch in args for ch in '="\':_[]{}'):
        return ' '
    words = _ALPHA_TOKEN.findall(args)
    if (len(words) <= 2
            and not any(w.casefold() in _EN_CLAUSE_WORDS or w.casefold() in _TITLE_FORBIDDEN_WORDS for w in words)
            and not _looks_like_english_sentence(args)):
        return ' '
    return match.group(0)


def _mask_gate_non_prose(text):
    """Mask unambiguous non-prose Weibo/technical tokens for Chinese text in text_gate_state.

    Never inserts '/' (which could trigger is_proper_list) and never strips arbitrary alphanumeric words
    from English clauses; unit specs keep their leading number while dropping only the unit suffix.
    """
    plain = _FENCED_CODE.sub('\n', text)
    plain = _INLINE_CODE.sub(' ', plain)
    plain = _URL.sub(' ', plain)
    plain = _EMAIL.sub(' ', plain)
    plain = _GATE_CALL_EXPR.sub(_mask_safe_call_expr, plain)
    plain = _BARE_DOMAIN.sub(' ', plain)
    plain = _PATH_TOKEN.sub(' ', plain)
    plain = _GATE_WEIBO_TOPIC.sub(_mask_strict_weibo_topic, plain)
    plain = _GATE_TAG_SINGLE.sub(_mask_strict_single_tag, plain)
    plain = _GATE_HANDLE.sub(' ', plain)
    plain = _CLIPPED_URL.sub('', plain)
    plain = _GATE_ID_LABEL.sub(' ', plain)
    plain = _GATE_CLI_FLAG.sub(' ', plain)
    plain = _GATE_UNIT_SPEC.sub(r'\1', plain)
    return plain


def _strip_non_han_gate_line(text):
    """Strip only unambiguous non-Han metadata tokens without calling broad _TAG_OR_HANDLE."""
    plain = _mask_gate_non_prose(text)
    plain = _GATE_ALNUM_CODE.sub(' ', plain)
    plain = _CODE_TOKEN.sub(' ', plain)
    plain = _VERSION_NUM.sub(' ', plain)
    plain = _MODEL_CODE.sub(' ', plain)
    return plain


def _is_strict_gate_command_or_code_line(raw_line):
    """Allow shell/code lines in non-Han path only when backed by explicit CLI/code syntax (never bare English prose)."""
    if not _is_command_or_code_line(raw_line):
        return False
    s = raw_line.strip()
    if s.startswith('```'):
        return True
    if _SHELL_PROMPT.match(s) or _CLI_SYNTAX.search(s):
        return True
    if _INLINE_CLI_CMD.fullmatch(s):
        return True
    return bool(_GATE_CODE_LINE_SYNTAX.search(s))


def _is_non_translate_gate_line(raw_line):
    """Return True when a non-Han line is purely metadata/ID/@handle/#id-tag#/code/strict brand-model identifier."""
    if not isinstance(raw_line, str) or not raw_line.strip():
        return True
    if _HAN.search(raw_line):
        return False
    stripped = _strip_non_han_gate_line(raw_line).strip()
    if not any(ch.isalpha() for ch in stripped):
        return True
    if _has_non_latin_alpha(stripped):
        return False
    if _is_strict_gate_command_or_code_line(raw_line):
        return True
    if _is_short_attribution_line(raw_line):
        rest = _ATTR_PREFIX.sub('', raw_line.strip()).strip(' )]}.,;:')
        rest_clean = _strip_non_han_gate_line(rest).strip(' )]}.,;:')
        if not any(ch.isalpha() for ch in rest_clean):
            return True
        if _GATE_STRICT_ATTR_PREFIX.match(raw_line.strip()) and _is_strict_gate_entity_phrase(rest):
            return True
    if is_proper_list(raw_line):
        list_body = re.sub(r'^\s*(?:[-*•·]|\d+[.)])\s+', '', raw_line.strip())
        parts = [p.strip(' ()[]') for p in _LIST_SPLIT.split(list_body) if p.strip(' ()[]')]
        if parts and all(
            not any(ch.isalpha() for ch in _strip_non_han_gate_line(part)) or _is_strict_gate_entity_phrase(part)
            for part in parts
        ):
            return True
    if not _is_allowed_non_han_line(raw_line) or _looks_like_english_sentence(raw_line):
        return False
    return _is_strict_gate_entity_phrase(raw_line.strip())


def text_gate_state(text, *, strict=True):
    """Unified tri-state gate shared by translation dispatch and public release.

    Returns:
      - 'no_translate': empty, non-alphabetic, or pure non-Han metadata/ID/@handle/#topic#/code/short brand-model name
      - 'chinese': passes Chinese release check (public_text when strict, _native_chinese_prose when relaxed),
        including Chinese text whose non-Han fragments are limited to safe Weibo/technical tokens
      - 'translate': contains foreign / untranslated prose and needs translation before public release
    """
    if not isinstance(text, str) or not text.strip():
        return 'no_translate'
    stripped = _URL.sub('', text)
    if not any(ch.isalpha() for ch in stripped):
        return 'no_translate'
    check = public_text if strict else _native_chinese_prose
    if check(text):
        return 'chinese'
    if not _HAN.search(stripped):
        no_code = _FENCED_CODE.sub('\n', text)
        lines = [line for line in no_code.splitlines() if line.strip()]
        if not lines or all(_is_non_translate_gate_line(line) for line in lines):
            return 'no_translate'
        return 'translate'
    if not has_untranslated_english(text):
        masked = _mask_gate_non_prose(text)
        if masked != text and check(masked):
            return 'chinese'
    return 'translate'


def _has_media(item, blocks, *, bq_status='none', bq_public=None):
    blogger = item.get('blogger')
    media = _clean_media_list(blogger.get('media')) if isinstance(blogger, dict) else []
    q_media = (bq_public.get('media') if isinstance(bq_public, dict) else None) if isinstance(blogger, dict) else None
    has_block_img = any(isinstance(b, dict) and b.get('type') == 'img' and _safe_media_url(b.get('src')) for b in blocks)
    if isinstance(blogger, dict) and bq_status == 'strip' and not media and not has_block_img:
        return False
    return bool(
        (isinstance(item.get('image'), dict) and _safe_media_url(item['image'].get('url')))
        or _valid_local_ref(item.get('image_local'))
        or bool(media)
        or (isinstance(q_media, list) and bool(q_media))
        or has_block_img
    )


def _fields(row, *keys):
    return {key: row[key] for key in keys if key in row}


def _valid_local_ref(value):
    if not isinstance(value, dict) or not isinstance(value.get('path'), str) or not value['path']:
        return False
    rel = value.get('rel')
    if rel is not None and (not isinstance(rel, str) or rel.startswith('/') or '..' in rel.split('/')):
        return False
    for dim in ('width', 'height'):
        if dim in value and not (isinstance(value[dim], int) and not isinstance(value[dim], bool) and value[dim] > 0):
            return False
    return True


def _safe_media_url(value):
    if not isinstance(value, str) or not value:
        return False
    if _is_url(value, allow_empty=False):
        parts = urlsplit(value)
        return parts.username is None and parts.password is None
    if (value.startswith('media/') and '..' not in value.split('/')
            and not any(c == '\\' or c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)):
        return True
    return False


_MAX_PUBLIC_CHAPTERS = 40
_MAX_CHAPTER_TITLE_CHARS = 120
_CHAPTER_CTRL_ZW = re.compile(r'[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\ufeff]+')
_CHAPTER_BILINGUAL_SEP = re.compile(r'(?:——|—|–|[ \t]+[-/|·•][ \t]+|[：:][ \t]+)')
_CHAPTER_PAREN_GROUP = re.compile(r'[（(]([^）)]+)[）)]')
_CHAPTER_MULTI_SENTENCE = re.compile(r'[.!?][ \t]+[A-Z]')


def _clean_chapter_title(value):
    if not isinstance(value, str) or '\n' in value or '\r' in value:
        return ''
    cleaned = _CHAPTER_CTRL_ZW.sub(' ', value)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    if not cleaned:
        return ''
    if len(cleaned) > _MAX_CHAPTER_TITLE_CHARS:
        cleaned = cleaned[:_MAX_CHAPTER_TITLE_CHARS].rstrip() + '…'
    return cleaned


def _is_bilingual_chapter_title(title):
    """Allow concise single-line bilingual YouTube chapter headings with a genuine Chinese half."""
    if not isinstance(title, str) or not title or len(title) > _MAX_CHAPTER_TITLE_CHARS + 1:
        return False
    if not _HAN.search(title):
        return False
    parts = [part.strip() for part in _CHAPTER_BILINGUAL_SEP.split(title) if part.strip()]
    if len(parts) >= 2:
        has_valid_zh = any(len(_HAN.findall(part)) >= 2 and public_text(part) for part in parts)
        if has_valid_zh and all(not _CHAPTER_MULTI_SENTENCE.search(part) for part in parts if not _HAN.search(part)):
            return True
    for match in _CHAPTER_PAREN_GROUP.finditer(title):
        inner = match.group(1).strip()
        if len(_HAN.findall(inner)) >= 2 and public_text(inner):
            outer = _CHAPTER_PAREN_GROUP.sub(' ', title).strip()
            if not _CHAPTER_MULTI_SENTENCE.search(outer):
                return True
    return False


def _is_public_chapter_title(title):
    if not isinstance(title, str) or not title:
        return False
    if public_text(title):
        return True
    if text_gate_state(title, strict=True) == 'no_translate':
        return True
    return _is_bilingual_chapter_title(title)


def _clean_media_chapters(raw_chapters, *, duration_ms=None):
    if not isinstance(raw_chapters, list):
        return []
    dur_ms = (
        duration_ms
        if isinstance(duration_ms, int) and not isinstance(duration_ms, bool) and duration_ms > 0
        else None
    )
    out = []
    prev_start = -1
    for row in raw_chapters:
        if not isinstance(row, dict):
            continue
        start_s = row.get('start_s')
        if not isinstance(start_s, int) or isinstance(start_s, bool) or start_s < 0 or start_s <= prev_start:
            continue
        if dur_ms is not None and start_s * 1000 >= dur_ms:
            continue
        prev_start = start_s
        title = ''
        title_zh = _clean_chapter_title(row.get('title_zh'))
        if title_zh and public_text(title_zh):
            title = title_zh
        else:
            cand = _clean_chapter_title(row.get('title'))
            if cand and _is_public_chapter_title(cand):
                title = cand
        if not title:
            continue
        out.append({'start_s': start_s, 'title': title})
        if len(out) >= _MAX_PUBLIC_CHAPTERS:
            break
    return out


def _clean_media_list(raw_media):
    if not isinstance(raw_media, list):
        return []
    out = []
    for row in raw_media:
        if not isinstance(row, dict):
            continue
        if row.get('type') not in MEDIA_TYPES or not _safe_media_url(row.get('url')):
            continue
        entry = _fields(row, 'type', 'url', 'preview_url', 'duration_ms', 'width', 'height', 'local', 'preview_local')
        if 'preview_url' in entry and not _safe_media_url(entry['preview_url']):
            entry.pop('preview_url', None)
        if 'local' in entry and not _valid_local_ref(entry['local']):
            entry.pop('local', None)
        if 'preview_local' in entry and not _valid_local_ref(entry['preview_local']):
            entry.pop('preview_local', None)
        if row.get('type') == 'youtube' and 'chapters' in row:
            chapters = _clean_media_chapters(row.get('chapters'), duration_ms=entry.get('duration_ms'))
            if chapters:
                entry['chapters'] = chapters
        out.append(entry)
    return out


def _clean_quote_meta(quote):
    out = {}
    if isinstance(quote.get('handle'), str) and quote['handle']:
        out['handle'] = quote['handle']
    if isinstance(quote.get('display_name'), str) and quote['display_name']:
        out['display_name'] = quote['display_name']
    if _safe_media_url(quote.get('avatar')):
        out['avatar'] = quote['avatar']
    if _valid_local_ref(quote.get('avatar_local')):
        out['avatar_local'] = deepcopy(quote['avatar_local'])
    if isinstance(quote.get('published_at'), str) and quote['published_at']:
        out['published_at'] = quote['published_at']
    elif 'published_at' in quote and quote['published_at'] is None:
        out['published_at'] = None
    if _is_url(quote.get('url'), allow_empty=False):
        out['url'] = quote['url']
    if quote.get('kind') == 'forward':
        out['kind'] = 'forward'
    return out


QUOTE_TRANSLATION_TIMEOUT = timedelta(hours=2)
_TERMINAL_QUOTE_STATUSES = frozenset(('retry_exhausted', 'unavailable'))


def _parse_aware_iso(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
    except (ValueError, OverflowError):
        return None
    return moment if moment.tzinfo is not None else None


def _resolve_blogger_quote(quote, *, has_comment, fetched_at=None, published_at=None, now=None):
    """Resolve blogger.quote via the unified tri-state gate (zero untranslated English leaks)."""
    if not isinstance(quote, dict):
        return 'none', '', None
    is_forward = quote.get('kind') == 'forward'
    raw_text = quote.get('text')
    text_zh = quote.get('text_zh')
    meta = _clean_quote_meta(quote)
    media = _clean_media_list(quote.get('media'))

    if isinstance(text_zh, str) and text_zh.strip() and public_text(text_zh):
        zh = text_zh.strip()
        pub = {**meta, 'text': zh, 'text_zh': zh}
        if media:
            pub['media'] = media
        return 'ready_translated', zh, pub

    if isinstance(raw_text, str) and raw_text.strip():
        state = text_gate_state(raw_text, strict=True)
        if state in ('no_translate', 'chinese'):
            pub = {**meta, 'text': raw_text}
            if media:
                pub['media'] = media
            return ('ready_passthrough' if state == 'no_translate' else 'ready_native'), raw_text, pub
    elif (raw_text is None or isinstance(raw_text, str)) and media:
        pub = {**meta, 'text': '', 'media': media}
        return 'ready_passthrough', '', pub

    if is_forward:
        return 'block_item', '', None
    if has_comment:
        terminal = quote.get('translation_status')
        if terminal in _TERMINAL_QUOTE_STATUSES:
            pub = {**meta, 'text': '', 'translation_status': terminal}
            return 'unavailable_placeholder', '', pub
        if now is not None and getattr(now, 'tzinfo', None) is not None:
            wait_since = _parse_aware_iso(fetched_at) or _parse_aware_iso(published_at)
            if wait_since is not None and (now - wait_since) > QUOTE_TRANSLATION_TIMEOUT:
                pub = {**meta, 'text': '', 'translation_status': 'unavailable'}
                return 'unavailable_placeholder', '', pub
        pub = {**meta, 'text': '', 'translation_pending': True, 'translation_status': 'pending'}
        return 'pending_placeholder', '', pub
    return 'strip', '', None


def _resolve_blogger_reply(reply):
    """blogger.reply_to: always keep 「回复 @handle」; show the summary only when it is ready Chinese or needs no translation."""
    if not isinstance(reply, dict) or not isinstance(reply.get('handle'), str) or not reply['handle']:
        return None
    out = {'handle': reply['handle']}
    text_zh, raw = reply.get('text_zh'), reply.get('text')
    if isinstance(text_zh, str) and text_zh.strip() and public_text(text_zh):
        out['text'] = out['text_zh'] = text_zh.strip()
    elif isinstance(raw, str) and raw.strip() and text_gate_state(raw, strict=True) in ('no_translate', 'chinese'):
        out['text'] = raw
    if _is_url(reply.get('url'), allow_empty=False):
        out['url'] = reply['url']
    return out


def _public_discussion(container, *, strict=True, blogger_quote=None, replace_quote=False):
    if not isinstance(container, dict):
        return
    check_quote = public_text if strict else _native_chinese_prose
    check_optional = _public_optional if strict else _native_optional
    quote = container.get('quote')
    if 'quote' in container:
        if replace_quote:
            container['quote'] = blogger_quote
        else:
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
            if comment.get('avatar') is not None and not _safe_media_url(comment['avatar']):
                comment.pop('avatar', None)
            if 'url' in comment and not _is_url(comment['url'], allow_empty=False):
                comment.pop('url', None)
            translated = row.get('text_zh', '')
            if isinstance(translated, str) and translated.strip() and public_text(translated):
                comment['text'] = comment['text_zh'] = translated.strip()
            else:
                raw_text = comment.get('text')
                if not isinstance(raw_text, str) or not raw_text.strip():
                    continue
                if text_gate_state(raw_text, strict=True) == 'translate':
                    continue
            if not check_optional(comment.get('reply_text')):
                comment.pop('reply_text', None)
            comments.append(comment)
        container['comments'] = comments
    if 'media' in container:
        container['media'] = _clean_media_list(container['media'])


_CHAIN_HEAD = re.compile(r'^(?://@|回复@)[^\s:：/@]{1,30}[:：]\s*')


def _public_forward_chain(chain, *, strict):
    """微博转发链按行（每段 //@某人: 或 回复@某人:）判定：昵称不参与判定，段内容和正文用同一道翻译闸门；
    没过的段不显示，过了的段照常上架。链没有翻译步骤，所以不能整条一刀切，也不额外放宽。"""
    if not isinstance(chain, str):
        return ''
    check = _public_optional if strict else _native_optional
    kept = []
    for line in chain.split('\n'):
        if not line.strip():
            continue
        head = _CHAIN_HEAD.match(line)
        content = line[head.end():] if head else line
        if check(content):
            kept.append(line)
    return '\n'.join(kept)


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

    plain = tr.get('body')
    if is_web_news(item):
        blocks = _bound_article_blocks(item, tr)
        text = blocks_text(blocks)
        if blocks and blocks_public_ok(blocks) and usable(blocks_gate_text(blocks)):
            return text, blocks
        return (plain, []) if usable(plain) else ('', [])

    layout = tr.get('blocks') or []
    source_parts = tuple(t for t in _block_texts(source_blocks) if has_text(t)) or tuple(
        line for line in source_body.splitlines() if has_text(line))
    layout_parts = tuple(t for t in _block_texts(layout) if has_text(t)) if valid_body_blocks(layout) else ()
    layout_text = '\n'.join(layout_parts) if len(layout_parts) >= len(source_parts) else ''
    if usable(plain):
        # A shorter layout must not override a good plain-text body in the browser.
        matching_layout = usable(layout_text) and _comparison_text(plain) == _comparison_text(layout_text)
        return plain, layout if matching_layout else []
    return (layout_text, layout) if usable(layout_text) else ('', [])


def site_item(item, *, now=None):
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
    if item.get('web_body_source') == 'summary_only' and item.get('source_id') not in summary_only_sources():
        return None
    summary_only_news = _is_summary_only_web_news(item)
    zh_hint = _is_zh_hint_web_news(item)
    if summary_only_news and not _is_url(item.get('url'), allow_empty=False):
        return None
    raw_blocks = item.get('blocks')
    if raw_blocks is not None and not isinstance(raw_blocks, list):
        return None
    raw_blocks = raw_blocks or []
    web = is_web_news(item)
    discarded_layout = False
    if web:
        verified = _verified_article_blocks(item)
        discarded_layout = bool(raw_blocks) and not verified
        item = {**item, 'blocks': verified}
    source_title = item.get('title')
    source_summary = item.get('summary')
    source_body = item.get('body')
    if any(value is not None and not isinstance(value, str) for value in (source_title, source_summary, source_body)):
        return None
    source_title = source_title or ''
    source_summary = source_summary or ''
    source_body = source_body or ''
    source_blocks = item.get('blocks') or []
    tr = item.get('translation') if item.get('translated') is True else None
    tr = tr if isinstance(tr, dict) else {}
    if item.get('source_id') == 'liberty-street-economics' and tr.get('body'):
        tr = {**tr, 'body': strip_liberty_citation(tr['body'])}
    untitled = not source_title and item['kind'] == 'post'
    placeholder = source_body.strip() == '正文待译'
    body_parts = [source_body if not placeholder else '', *_block_texts(source_blocks)]
    has_body = any(has_text(text) for text in body_parts)
    bare_forward = _is_bare_tg_forward(item, has_body, source_summary)
    raw_blogger = item.get('blogger') if item['kind'] == 'post' and isinstance(item.get('blogger'), dict) else None
    raw_bquote = raw_blogger.get('quote') if raw_blogger is not None else None
    has_blogger_comment = has_text(source_title) or has_text(source_summary) or has_body
    bq_status, bq_text, bq_public = _resolve_blogger_quote(
        raw_bquote,
        has_comment=has_blogger_comment,
        fetched_at=item.get('fetched_at'),
        published_at=item.get('published_at'),
        now=now,
    )
    if bq_status == 'block_item':
        return None
    bare_blogger_forward = isinstance(raw_bquote, dict) and raw_bquote.get('kind') == 'forward' and not has_body and not has_text(source_summary)
    translated_quote_text = None
    plain_native = not discarded_layout or native_body(item)
    strict = not plain_native or requires_chinese_release(item)
    if not strict:
        if web and item.get('web_body_source') == 'summary':
            return None
        title, summary, body, blocks = source_title, source_summary, source_body, source_blocks
        if summary_only_news:
            if not has_text(summary):
                return None
            blocks = []
        if bare_forward:
            q_text = (item.get('quote') or {}).get('text') or ''
            if has_text(q_text) and not _native_chinese_prose(q_text):
                return None
        if placeholder:
            if item['kind'] != 'post' or not has_chinese_body(summary):
                return None
            body = ''
        if untitled:
            safe_quote_text = bq_text if bq_status in ('ready_translated', 'ready_native') else None
            excerpts = (summary, *body.splitlines(), *_block_texts(blocks), safe_quote_text)
            title = next((summary_of(text) for text in excerpts if has_chinese_body(text)), '')
            if not title:
                title = next(
                    (summary_of(text) for text in (summary, *body.splitlines(), bq_text if bq_status == 'ready_passthrough' else None)
                     if isinstance(text, str) and text.strip() and text_gate_state(text, strict=True) == 'no_translate'),
                    '',
                )
            if not has_chinese_body(summary):
                if has_text(summary) and text_gate_state(summary, strict=True) == 'no_translate':
                    pass
                elif has_text(body) and text_gate_state(body, strict=True) == 'no_translate':
                    summary = summary_of(body)
                else:
                    summary = title
        if _repo_title(item) and title in (None, '', source_title) and chinese_text(summary):
            title = f'{source_title} · {summary}'
        if not has_text(title) and not (untitled and _has_media(item, blocks, bq_status=bq_status, bq_public=bq_public)):
            return None
        localized = False
    else:
        lang_prefix = (item.get('lang') or '').lower().split('-', 1)[0]
        mul_proper_title = (
            item['kind'] == 'post'
            and lang_prefix == 'mul'
            and (is_short_proper_title(source_title) or is_proper_list(source_title))
        )
        native_title_ready = untitled or public_text(source_title) or _repo_title(item) or mul_proper_title
        native_summary_ready = _public_optional(source_summary)
        title = source_title if (public_text(source_title) or mul_proper_title) else tr.get('title')
        summary = source_summary if native_summary_ready else tr.get('summary')
        if not native_summary_ready and not public_text(summary):
            return None
        if not native_summary_ready and web and tr.get('summary_source') != source_summary:
            return None
        summary = summary or ''
        pending = item.get('web_body_pending') is True or tr.get('body_pending') is True
        pre_source_blocks_synced = (
            bool(source_blocks)
            and not placeholder
            and _has_pre_block(source_blocks)
            and valid_body_blocks(source_blocks)
            and (not source_body.strip() or source_body.strip() == blocks_text(source_blocks).strip())
        )
        if pre_source_blocks_synced:
            blocks_has_text = has_text(blocks_text(source_blocks))
            native_body_ready = plain_native and (not blocks_has_text or blocks_public_ok(source_blocks))
            has_public_source_body = blocks_public_ok(source_blocks)
        else:
            native_body_ready = plain_native and all(_public_optional(text) for text in body_parts)
            has_public_source_body = any(public_text(text) for text in body_parts)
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
        elif bare_blogger_forward:
            if pending or placeholder:
                return None
            body, blocks = '', []
            needs_body = False
        elif preview_card:
            has_tr_body = has_text(tr.get('body')) or bool(tr.get('blocks'))
            if not has_body or not native_body_ready:
                if has_body and has_tr_body:
                    body, blocks = _complete_translation(item, tr, title, summary, source_body, source_summary, source_blocks)
                    if not body:
                        return None
                else:
                    body, blocks = '', []
            elif not has_public_source_body:
                body, blocks = '', []
            else:
                body, blocks = source_body, source_blocks
            needs_body = not native_body_ready or body != source_body
        elif summary_only_news:
            if pending or placeholder or not has_text(summary):
                return None
            proper_echo_summary = web and is_proper_title_echo(source_title, title)
            if proper_echo_summary:
                title = compose_proper_web_title(source_title, summary=summary)
            if not zh_hint:
                if not native_title_ready and not (public_text(title) if proper_echo_summary else chinese_text(title)):
                    return None
                if not native_summary_ready and not chinese_text(summary):
                    return None
            body, blocks = '', []
            needs_body = False
        else:
            if item.get('web_body_source') in ('summary', 'summary_only', 'unknown') or not has_body or placeholder:
                return None
            if native_body_ready and not has_public_source_body:
                return None
            needs_body = not native_body_ready
            body, blocks = source_body, source_blocks
            if needs_body:
                if pending or (web and item.get('web_body_source') != 'article' and any(
                        block.get('local') for block in raw_blocks if isinstance(block, dict))):
                    return None
                body, blocks = _complete_translation(item, tr, title, summary, source_body, source_summary, source_blocks)
                if not body:
                    return None
        if untitled:
            safe_quote_text = bq_text if bq_status in ('ready_translated', 'ready_native') else None
            excerpts = (summary, *body.splitlines(), *_block_texts(blocks), safe_quote_text)
            title = next((summary_of(text) for text in excerpts if public_text(text)), '')
            if not title and bq_status == 'ready_passthrough' and bq_text:
                title = summary_of(bq_text)
            if not public_text(summary):
                if has_text(summary) and text_gate_state(summary, strict=True) == 'no_translate':
                    pass
                elif has_text(body) and text_gate_state(body, strict=True) == 'no_translate':
                    summary = summary_of(body)
                else:
                    summary = title
        if _repo_title(item) and title in (None, '', source_title) and public_text(summary):
            title = f'{source_title} · {summary}'
        if web and is_proper_title_echo(source_title, title):
            title = compose_proper_web_title(source_title, summary=summary, body=body, blocks=blocks)
        title_ok = (
            public_text(title)
            or (bare_blogger_forward and bq_status == 'ready_passthrough'
                and (has_text(title) or bool((bq_public or {}).get('media'))))
            or (
                item['kind'] == 'post'
                and lang_prefix == 'mul'
                and (is_short_proper_title(title) or is_proper_list(title))
                and (public_text(summary) or public_text(body))
            )
        )
        if not title_ok:
            return None
        localized = bool(tr) and (not native_title_ready or not native_summary_ready or needs_body)
        # 无标题帖的 title 只是闸门用的摘录，不会发出去，不参与比对
        if localized and (untitled or title == source_title) and summary == source_summary and body == source_body and blocks == source_blocks:
            localized = False   # 发出去的就是原文（没用上任何译文）：不标「译」

    if web and not has_body:
        blocks = []
    keep = ('id', 'kind', 'channel', 'source_id', 'source_name', 'url', 'published_at', 'fetched_at',
            'image', 'image_local', 'blogger', 'tg', 'quote', 'fold_preferred', 'highlight', 'highlight_date')
    out = {key: deepcopy(item[key]) for key in keep if key in item}
    if item['kind'] == 'post':
        if 'body_status' in item:  # Legacy blogger metadata, not a news body status or visible text.
            out['body_status'] = deepcopy(item['body_status'])
        if not source_title:
            # An untitled post keeps the text-led card layout, translated or not; the synthesized
            # title above only feeds the release gate and must not reach the page.
            title = ''
    out.update(title=title, summary=summary, body=body, lang='zh',
               translated=localized, chinese_release=True)
    if localized:
        out['translation'] = {'title': title, 'summary': summary, 'body': body,
                              'engine': tr.get('engine', ''), 'label': '机器翻译'}
    if isinstance(out.get('blogger'), dict):
        out['blogger'] = _fields(out['blogger'], 'platform', 'handle', 'display_name', 'avatar', 'avatar_local',
                                 'verified', 'metrics', 'media', 'quote', 'reply_to', 'comments', 'forward_chain')
        if 'forward_chain' in out['blogger']:
            chain = _public_forward_chain(out['blogger']['forward_chain'], strict=strict)
            if chain:
                out['blogger']['forward_chain'] = chain
            else:
                out['blogger'].pop('forward_chain')
        if 'reply_to' in out['blogger']:
            reply = _resolve_blogger_reply(out['blogger']['reply_to'])
            if reply is None:
                del out['blogger']['reply_to']
            else:
                out['blogger']['reply_to'] = reply
    if isinstance(out.get('tg'), dict):
        out['tg'] = _fields(out['tg'], 'views', 'views_label', 'reactions', 'comments_total', 'comments',
                            'media', 'video_unavailable', 'fetched_at')
    source_locals = {b['src']: b['local'] for b in source_blocks
                     if isinstance(b, dict) and b.get('type') == 'img' and isinstance(b.get('local'), dict)}
    out['blocks'] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        public_block = deepcopy(_fields(block, 'type', 'text', 'level', 'items', 'src', 'width', 'height', 'alt', 'missing'))
        if web and not localized and valid_finance_table(block):
            public_block['table'] = deepcopy(block['table'])
        if block.get('type') == 'img' and block.get('src') in source_locals:
            public_block['local'] = deepcopy(source_locals[block['src']])
        out['blocks'].append(public_block)
    for key, fields in (('image', ('url', 'width', 'height', 'alt')),
                        ('image_local', ('path', 'rel', 'width', 'height', 'alt'))):
        if isinstance(out.get(key), dict):
            out[key] = _fields(out[key], *fields)
    alt_ok = _public_optional if (strict or zh_hint) else _native_optional
    for image in (out.get('image'), out.get('image_local'), *out['blocks']):
        if isinstance(image, dict) and not alt_ok(image.get('alt')):
            image.pop('alt', None)
    if isinstance(out.get('quote'), dict):
        if translated_quote_text is not None:
            out['quote']['text'] = translated_quote_text
        elif isinstance(tr.get('quote_text'), str) and public_text(tr['quote_text']):
            out['quote']['text'] = tr['quote_text']
    _public_discussion(out, strict=strict)
    _public_discussion(out.get('blogger'), strict=strict, blogger_quote=bq_public, replace_quote=True)
    _public_discussion(out.get('tg'), strict=strict)
    if bare_forward and not (isinstance(out.get('quote'), dict) and out['quote'].get('text')):
        return None
    blogger_out = out.get('blogger')
    if (
        item['kind'] == 'post'
        and isinstance(blogger_out, dict)
        and blogger_out.get('platform') == 'blog'
        and (
            item.get('subscription_preview') is True
            or ('blog', blogger_out.get('handle')) in _preview_accounts()
            or (not has_text(body) and not out['blocks'])
        )
    ):
        out['subscription_preview'] = True
    return out


def _orig_text_block_shape(blocks):
    shape = []
    for block in blocks if isinstance(blocks, list) else ():
        if not isinstance(block, dict):
            continue
        kind = block.get('type')
        if kind in ('p', 'h', 'quote', 'pre'):
            shape.append((kind, 1))
        elif kind in ('ul', 'ol') and isinstance(block.get('items'), list):
            shape.append((kind, len(block['items'])))
    return shape


def orig_text_payload(source, public, *, preview_policies=None):
    """Build the plain-text on-demand original payload with strict field-by-field parity.

    Returns None for untranslated items, preview posts, or items without aligned original text.
    """
    if not isinstance(source, dict) or not isinstance(public, dict):
        return None
    if public.get('translated') is not True:
        return None
    item_id = public.get('id')
    if not isinstance(item_id, str) or not item_id or source.get('id') != item_id:
        return None
    if (_is_preview_post(source) or _is_preview_post(public)
            or source.get('web_body_source') == 'summary_only'
            or source.get('preview_policy') or public.get('preview_policy')
            or source.get('subscription_preview') or public.get('subscription_preview')):
        return None
    if preview_policies:
        for candidate in (source, public):
            if candidate.get('kind') == 'post':
                blogger = candidate.get('blogger') or {}
                if isinstance(blogger, dict) and preview_policies.get((blogger.get('platform'), blogger.get('handle'))):
                    return None

    payload = {'v': 1, 'id': item_id}
    pub_title, src_title = public.get('title'), source.get('title')
    if isinstance(pub_title, str) and pub_title.strip() and isinstance(src_title, str) and src_title.strip():
        payload['title'] = src_title

    pub_summary, src_summary = public.get('summary'), source.get('summary')
    if isinstance(pub_summary, str) and pub_summary.strip() and isinstance(src_summary, str) and src_summary.strip():
        payload['summary'] = src_summary

    pub_tr = public.get('translation') if isinstance(public.get('translation'), dict) else {}
    body_pending = public.get('web_body_pending') is True or pub_tr.get('body_pending') is True
    pub_body = public.get('body')
    pub_blocks = public.get('blocks')
    pub_blocks = pub_blocks if isinstance(pub_blocks, list) and len(pub_blocks) > 0 else []
    pub_has_body = (not body_pending) and isinstance(pub_body, str) and bool(pub_body.strip())

    if pub_has_body:
        if pub_blocks:
            pub_texts = list(_block_texts(pub_blocks))
            src_blocks = (_verified_article_blocks(source) if is_web_news(source)
                          else (source.get('blocks') if isinstance(source.get('blocks'), list) else []))
            src_texts = list(_block_texts(src_blocks))
            if (pub_texts and len(src_texts) == len(pub_texts)
                    and _orig_text_block_shape(src_blocks) == _orig_text_block_shape(pub_blocks)
                    and all(isinstance(text, str) for text in src_texts)
                    and any(text.strip() for text in src_texts)):
                payload['texts'] = src_texts
        else:
            src_body = source.get('body')
            if isinstance(src_body, str) and src_body.strip() and src_body.strip() != '正文待译':
                payload['body'] = src_body

    if not any(key in payload for key in ('title', 'summary', 'texts', 'body')):
        return None
    return payload

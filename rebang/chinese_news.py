"""Chinese-first public projection for official web news; never mutate source snapshots."""
from copy import deepcopy
import hashlib
import json
import re
from functools import lru_cache

from rebang.bloggers.common import blocks_text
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


_GREEK_RUN = re.compile(r'[Α-Ωα-ωϐ-Ͽἀ-῾]+')
_MODEL = re.compile(r'(?:[A-Z]{1,8}[ -]?)?[0-9]+(?:[.,-][0-9]+)*(?:[A-Z]{1,4})?')
_CODE = re.compile(r'(?:[A-Za-z_][\w.]*\s*\([^\n]*\)|(?:npm|pip|cargo|git|uv) [\w./@-]+(?: [\w./@-]+)*)')


def body_text_ready(text):
    if not has_text(text):
        return True
    for line in _URL.sub('', text).splitlines():
        line = line.strip()
        if not line or chinese_text(line):
            continue
        if _GREEK_RUN.fullmatch(line) or not any(ch.isalpha() for ch in line):
            continue
        if all(_MODEL.fullmatch(part.strip()) for part in line.split('/')):
            continue
        return False
    return True


def block_text_slots(blocks):
    """Only prose slots can require translation; stable structure is never translated."""
    for i, block in enumerate(blocks or ()):
        kind = block.get('type')
        if kind in ('p', 'h', 'quote', 'pre', 'img'):
            key = 'alt' if kind == 'img' else 'text'
            text = block.get(key)
            if kind != 'pre' or not (text and _CODE.fullmatch(text.strip())):
                yield (i, key), text
        elif kind in ('ul', 'ol'):
            for j, text in enumerate(block.get('items') or ()):
                yield (i, j), text


def native_blocks(blocks):
    return all(body_text_ready(text) for _, text in block_text_slots(blocks))


def mirrored_body(item):
    body, blocks = item.get('body'), item.get('blocks')
    return bool(body and blocks and body.strip() == blocks_text(blocks).strip())


def native_body(item):
    return (mirrored_body(item) or body_text_ready(item.get('body'))) and native_blocks(item.get('blocks'))


def blocks_source(item):
    raw = json.dumps([item.get('blocks'), item.get('image')], sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(raw.encode()).hexdigest()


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


def current_translated_blocks(item, translation):
    original, blocks = item.get('blocks'), translation.get('blocks')
    if (not isinstance(original, list) or not isinstance(blocks, list) or len(original) != len(blocks)
            or not all(isinstance(block, dict) for block in [*original, *blocks])
            or translation.get('blocks_source') != blocks_source(item)):
        return False
    restored = deepcopy(blocks)
    for (i, key), text in block_text_slots(original):
        if body_text_ready(text):
            continue
        block = restored[i]
        if isinstance(key, int):
            values = block.get('items')
            if not isinstance(values, list) or key >= len(values) or not chinese_text(values[key]):
                return False
            values[key] = text
        else:
            if not chinese_text(block.get(key)):
                return False
            block[key] = text
    return restored == original and native_blocks(blocks)


def public_item(item):
    """Return a safe public rendition or None. Raw originals remain for explicit expansion only."""
    if not is_web_news(item):
        return item
    if not needs_translation(item):
        # An old translation must not override valid original Chinese.
        return {**item, 'translated': False, 'translation': None} if item.get('translated') else item
    raw = item.get('translation')
    tr = dict(raw) if item.get('translated') is True and isinstance(raw, dict) else {}
    keep_title, keep_summary = native_title(item), native_summary(item)
    if not keep_title and not chinese_text(tr.get('title')):
        return None
    if not keep_summary and (not chinese_text(tr.get('summary')) or tr.get('summary_source') != item.get('summary')):
        return None
    if native_blocks(item.get('blocks')):
        tr.pop('blocks', None)
        tr.pop('blocks_source', None)
    elif not current_translated_blocks(item, tr):
        return None
    if mirrored_body(item):
        if tr.get('blocks'):
            tr['body'] = blocks_text(tr['blocks'])
        else:
            tr.pop('body', None)
    elif body_text_ready(item.get('body')):
        tr.pop('body', None)
    elif not chinese_text(tr.get('body')):
        return None
    if keep_title:
        tr['title'] = item['title']
    if keep_summary:
        tr['summary'] = item.get('summary') or ''
    tr.pop('body_pending', None)
    return {**item, 'lang': web_language(item), 'translated': True, 'translation': tr}

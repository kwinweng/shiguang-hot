"""Title-and-summary publication policy for the approved new subscriptions only."""
import re
from urllib.parse import urlsplit

from rebang.chinese_news import chinese_text
from rebang.contract import load_bloggers
from rebang.contract.schema import MT_LABEL

from .common import SUMMARY_CHARS, clip

FIELDS = ('title', 'summary')
REPAIR_LANG = 'en-x-subscription-repair'
_LATIN = re.compile(r'[A-Za-zÀ-ÖØ-öø-ÿ]+')
_LINK = re.compile(r'https?://[^\s，。；！？「」]+', re.I)
_CLAUSE = re.compile(r'[:：；;。!?！？\n]+')
_HAN = re.compile(r'[㐀-鿿]')


def editorial_url(url):
    """Daring Fireball's own articles, not linked-list posts, sponsors or podcasts."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (parts.scheme in ('http', 'https') and parts.netloc.lower() == 'daringfireball.net'
            and bool(re.fullmatch(r'/\d{4}/\d{2}/[^/]+/?', parts.path)))


def policies(config=None):
    return {(platform['id'], account['handle']): account['preview_policy']
            for platform in (config or load_bloggers())['platforms'] for account in platform['accounts']
            if account.get('preview_policy')}


def policy_for(item, configured):
    blogger = item.get('blogger') or {}
    return configured.get((blogger.get('platform'), blogger.get('handle'))) if item['kind'] == 'post' else None


def _latin_words(text):
    return _LATIN.findall(text.casefold())


def _english_clauses(text):
    for clause in _CLAUSE.split(_LINK.sub('', text)):
        words = _latin_words(clause)
        if len(words) >= 2 and not _HAN.search(clause):
            yield words


def _needs_chinese(text):
    return bool(_LATIN.search(_LINK.sub('', text))) and (
        not chinese_text(text) or any(_english_clauses(text)))


def _usable_translation(source, candidate):
    if not chinese_text(candidate) or any(_english_clauses(candidate)):
        return False
    words = ' ' + ' '.join(_latin_words(_LINK.sub('', candidate))) + ' '
    return not any((' ' + ' '.join(clause) + ' ') in words for clause in _english_clauses(source))


def _bounded_summary(text):
    return text if len(text) <= SUMMARY_CHARS else clip(text, SUMMARY_CHARS - 1)


def excerpt(item):
    """There is no full-body translation job or public body for these previews."""
    return {**item, 'summary': _bounded_summary(item['summary']), 'body': '', 'blocks': []}


def _lookup(text, lang, kind, translator, cache):
    if translator is not None:
        result = translator.translate_detailed([text], lang, [kind])
        return (result[0][0], result[1]) if result else None
    hit = cache.get(text, lang) if cache is not None else None
    return (hit['zh'], hit['engine']) if hit else None


def _preview_field_cached(text, prior, previous_engine, effective_cache):
    if _usable_translation(text, prior) and previous_engine:
        return True
    if effective_cache is None:
        return False
    hit = _lookup(text, 'en', 'title', None, effective_cache)
    if hit and _usable_translation(text, hit[0]):
        return True
    repair_hit = _lookup(text, REPAIR_LANG, 'title', None, effective_cache)
    return bool(repair_hit and _usable_translation(text, repair_hit[0]))


def translate_preview(item, policy, translator=None, cache=None, *, pregate=None):
    """Read exact-source hits, and only enqueue a repair for a bad primary translation."""
    orig_lang = str(item.get('lang') or '')
    item = excerpt(item)
    item.pop('translation_skipped_reason', None)
    previous = item.pop('translation', None)
    if not item.get('translated'):
        previous = None
    item['translated'] = False
    if policy == 'native_chinese':
        return item
    translated = {}
    engines = set()
    needs = [field for field in FIELDS if _needs_chinese(item[field])]
    if needs:
        # The adapter's combined title+description heuristic can miss a mixed item.
        item['lang'] = 'en'
        from rebang.translate.pregate import is_chinese_lang, is_translation_disabled, pregate_for_translator
        if not is_translation_disabled(translator) and not is_chinese_lang(orig_lang):
            effective_cache = cache if cache is not None else getattr(translator, 'cache', None)
            prior_engine = (previous or {}).get('engine')
            all_cached = all(
                _preview_field_cached(item[field], (previous or {}).get(field), prior_engine, effective_cache)
                for field in needs
            )
            if not all_cached:
                owned_pregate = pregate is None
                if pregate is None:
                    pregate = pregate_for_translator(translator)
                if pregate.enabled:
                    verdict = pregate.evaluate(item, source_lang=orig_lang)
                    if owned_pregate and pregate.dirty:
                        pregate.save()
                    if verdict.skip:
                        item['translation_skipped_reason'] = verdict.noise_category
                        return item
        for field in needs:
            text = item[field]
            kind = 'subscription-low' if policy == 'low_priority' else field
            prior = (previous or {}).get(field)
            if _usable_translation(text, prior) and previous.get('engine'):
                hit = (prior, previous['engine'])
            else:
                hit = _lookup(text, 'en', kind, translator, cache)
                if hit and not _usable_translation(text, hit[0]):
                    # Do not overwrite entries shared with older producers, or retry forever.
                    repair_translator = translator if getattr(translator, 'engine', None) == 'cache' else None
                    hit = _lookup(text, REPAIR_LANG, kind, repair_translator, cache)
                elif not hit:
                    hit = _lookup(text, REPAIR_LANG, kind, None, cache)
            if hit and _usable_translation(text, hit[0]):
                translated[field] = hit[0]
                engines.add(hit[1])
    if translated:
        item['translated'] = True
        item['translation'] = {**{field: '' if field in needs else item[field] for field in FIELDS},
                               **translated, 'engine': '+'.join(sorted(engines)), 'label': MT_LABEL}
    return item


def public_preview(item):
    """Fail closed before an incomplete post can enter a public page or search."""
    if not item.get('url') or not any(char.isalnum() for char in _LINK.sub('', item['title'])):
        return None
    tr = item.get('translation') if item.get('translated') else None
    needs = [field for field in FIELDS if _needs_chinese(item[field])]
    if needs and (not tr or not tr.get('engine') or any(not _usable_translation(item[f], tr.get(f)) for f in needs)):
        return None
    out = excerpt(item)
    out['subscription_preview'] = True
    out['translated'] = bool(needs)
    out['translation'] = None
    if needs:
        fields = {field: tr[field] if field in needs else out[field] for field in FIELDS}
        fields['summary'] = _bounded_summary(fields['summary'])
        out['translation'] = {**fields, 'engine': tr['engine'], 'label': MT_LABEL}
    return out

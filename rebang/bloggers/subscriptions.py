"""Title-and-summary publication policy for the approved new subscriptions only."""
import re
from urllib.parse import urlsplit

from rebang.chinese_news import chinese_text, has_text
from rebang.contract import load_bloggers

from rebang.contract.schema import MT_LABEL

FIELDS = ('title', 'summary')
_LATIN = re.compile(r'[A-Za-zÀ-ÖØ-öø-ÿ]')


def editorial_url(url):
    """Daring Fireball's own articles, not linked-list posts, sponsors or podcasts."""
    parts = urlsplit(url)
    return (parts.scheme == 'https' and parts.netloc == 'daringfireball.net'
            and bool(re.fullmatch(r'/\d{4}/\d{2}/[^/]+/?', parts.path)))


def policies(config=None):
    return {(platform['id'], account['handle']): account['preview_policy']
            for platform in (config or load_bloggers())['platforms'] for account in platform['accounts']
            if account.get('preview_policy')}


def policy_for(item, configured):
    blogger = item.get('blogger') or {}
    return configured.get((blogger.get('platform'), blogger.get('handle'))) if item['kind'] == 'post' else None


def _needs_chinese(text):
    return has_text(text) and bool(_LATIN.search(text)) and not chinese_text(text)


def excerpt(item):
    """There is no full-body translation job or public body for these previews."""
    return {**item, 'body': '', 'blocks': []}


def translate_preview(item, policy, translator=None, cache=None):
    """Use exact-source cache keys; only fresh input may enqueue (via translator)."""
    item = excerpt(item)
    item.pop('translation', None)
    item['translated'] = False
    if policy == 'native_chinese':
        return item
    translated = {}
    engines = set()
    needs = [field for field in FIELDS if _needs_chinese(item[field])]
    if needs:
        # The adapter's combined title+description heuristic can miss a mixed item.
        lang = item['lang'] = 'en'
        for field in needs:
            text = item[field]
            if translator is not None:
                kind = 'subscription-low' if policy == 'low_priority' else field
                result = translator.translate_detailed([text], lang, [kind])
                hit = (result[0][0], result[1]) if result else None
            else:
                cached = cache.get(text, lang) if cache is not None else None
                hit = (cached['zh'], cached['engine']) if cached else None
            if hit and chinese_text(hit[0]):
                translated[field] = hit[0]
                engines.add(hit[1])
    if translated:
        item['translated'] = True
        item['translation'] = {**{field: '' if field in needs else item[field] for field in FIELDS},
                               **translated, 'engine': '+'.join(sorted(engines)), 'label': MT_LABEL}
    return item


def public_preview(item):
    """Fail closed before an incomplete post can enter a public page or search."""
    if not item.get('url') or not item.get('title', '').strip():
        return None
    tr = item.get('translation') if item.get('translated') else None
    needed = any(_needs_chinese(item[field]) for field in FIELDS)
    for field in FIELDS:
        if _needs_chinese(item[field]) and not chinese_text((tr or {}).get(field)):
            return None
    out = excerpt(item)
    out['translated'] = needed
    out['translation'] = ({**{field: tr[field] if _needs_chinese(item[field]) else item[field] for field in FIELDS},
                           'engine': tr['engine'], 'label': MT_LABEL} if needed else None)
    return out

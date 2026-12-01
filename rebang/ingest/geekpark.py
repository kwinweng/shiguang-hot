"""Public GeekPark RSS; no verified full-text signal on the sampled source."""
import re
from urllib.parse import urlsplit

from shiguang.ingest import http

SOURCE_ID = 'geekpark'
HOST = 'www.geekpark.net'
FEED_URL = f'https://{HOST}/rss'
SUMMARY_CHARS = 300
_RULE_LABELS = ('极客早知道', '极客公园早报', '极客早报', '早报', '快讯合集')
_LABEL = '(?:' + '|'.join(_RULE_LABELS) + ')'
_SEPARATOR = r'[:：|｜丨·・—–-]'
_WRAPPED = rf'(?:【\s*{_LABEL}\s*】|\[\s*{_LABEL}\s*\]|（\s*{_LABEL}\s*）|\(\s*{_LABEL}\s*\))'
_ROUNDUP_RULES = tuple(map(re.compile, (
    rf'^{_WRAPPED}|{_WRAPPED}$',
    rf'^{_LABEL}(?:\s*{_SEPARATOR}|$)',
    rf'{_SEPARATOR}\s*{_LABEL}$',
)))
_ARTICLE = re.compile(r'/news/([0-9]+)/?\Z')


def article_url(value):
    try:
        parts = urlsplit(value or '')
    except ValueError:
        return ''
    match = _ARTICLE.fullmatch(parts.path)
    if parts.scheme not in ('https', 'http') or parts.netloc.lower() not in (HOST, 'geekpark.net') or not match:
        return ''
    return f'https://{HOST}/news/{match[1]}'


def is_roundup(title):
    return any(rule.search(title.strip()) for rule in _ROUNDUP_RULES)


def public_get(url, now):
    if url != FEED_URL:
        raise http.FetchFailure('invalid_url')
    # The only network request for this source is the public RSS. No redirects.
    response = http.request(url, follow_redirects=False)
    http.check(response, now)
    if response.status != 200:
        raise http.FetchFailure('no_article_body')
    return response.body


def public_article(item):
    if not isinstance(item, dict) or item.get('source_id') != SOURCE_ID:
        return item
    # Old verification records cannot authorize any article body or article-page media.
    withheld = {'body', 'blocks', 'author', 'image_local', 'translation', 'geekpark_fulltext', 'quote', 'tg'}
    result = {k: v for k, v in item.items() if k not in withheld}
    if isinstance(result.get('url'), str):
        result['url'] = article_url(result['url'])
    if isinstance(result.get('summary'), str):
        result['summary'] = result['summary'][:SUMMARY_CHARS].rstrip()
    return {**result, 'image': None, 'summary_only': True, 'translated': False}

"""Explicit dispositions for the 15 previously published BBC deep links.

Inventory: e3b6ac06's world details minus 54e912b9's detail index. Each
source URL was matched to the old public record and checked independently.
Four routes were renumbered and do not become retired if a build misses their
replacement. The other eleven have an explicit retirement disposition, but an
available same-story detail still takes precedence.
"""
import hashlib
import re
from urllib.parse import urlsplit

ORIGIN = 'https://www.bbc.co.uk'
RENUMBERED_ROUTES = (
    '/news/articles/ckp80jyz6dl8o#0', '/news/articles/cm15ekqvlezeo#0',
    '/news/articles/cm5y10yydln3o#0', '/news/articles/cvwy08g70ldko#0',
)
RETIRED_ROUTES = (
    '/news/articles/cwp9d85mlp88o#1', '/news/articles/cq36gk151xkdo#1',
    '/news/articles/cqkgr4g5nrnlo#1', '/news/articles/cmx2898wq2qjo#1',
    '/news/articles/c8wy5p4gdnwvo#0', '/news/articles/ckd71ypy9e8eo#1',
    '/news/articles/c820q9wgrpyyo#1', '/news/articles/cmy49de4xx1zo#1',
    '/news/articles/cq3dgpy9lem3o#1', '/news/articles/cw074p95ye5do#1',
    '/news/videos/cq808d704m22o#2',
)


def _story_path(url):
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if (parts.scheme == 'https' and parts.netloc in ('www.bbc.co.uk', 'www.bbc.com')
            and re.fullmatch(r'/news/(?:articles|videos)/[a-z0-9]+', parts.path)):
        return parts.path
    return None


def resolution(news, index, index_bytes):
    by_path = {}
    for row in news:
        if row['source_id'] == 'bbc-world' and row['id'] in index:
            path = _story_path(row.get('url'))
            if path:
                by_path.setdefault(path, set()).add(row['id'])
    decisions = {}
    for route in (*RENUMBERED_ROUTES, *RETIRED_ROUTES):
        old_id = f'bbc-world:{ORIGIN}{route}'
        if old_id in index:
            continue  # Existing route keeps the ordinary detail path.
        path = route.split('#', 1)[0]
        candidates = by_path.get(path, set())
        if len(candidates) == 1:
            decisions[old_id] = {'article': next(iter(candidates))}
        elif not candidates and route in RETIRED_ROUTES:
            decisions[old_id] = {'retired': ORIGIN + path}
        # Do not choose between ambiguous in-site candidates or redirect past them.
    return {'schema': 'rebang.legacy-bbc/1', 'index_sha256': hashlib.sha256(index_bytes).hexdigest(),
            'decisions': decisions}

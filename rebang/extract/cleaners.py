"""Site-specific HTML DOM noise cleaners (HTML layer only; never mutates cached blocks).

Operates exclusively on the parsed BeautifulSoup DOM inside `_extract_html` before
block extraction so previously cached `pages.json` entries and translation cache keys
are 100% untouched (item:840 W3-4).
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from bs4 import Tag

_WS_RE = re.compile(r'\s+')
_TITLE_PUNCT_RE = re.compile(r'[\s\u00a0]+')
_TITLE_SEP_RE = re.compile(r'\s+(?:[-|–—:•]|::)\s+')

# Exact-equality sets for `_drop_noise()` on `data-component` / `data-testid` (W3-4:
# never use substring regexes here, to guarantee `text-block`, `subheadline-block`,
# `image-block`, `unordered-list-block`, `ordered-list-block`, `quote-block` stay intact).
NOISE_DATA_COMPONENTS = frozenset({
    'byline-block',
    'timestamp',
    'topic-list',
    'links-block',
    'tag-list',
    'share-tools',
    'social-embed-consent',
    'media-credit',
    'advertisement-block',
    'ad-slot',
    'related-content',
    'related-topics',
    'more-on-this-story',
    'see-also',
    'social-links',
    'newsletter-signup',
    'podcast-promo',
})

NOISE_DATA_TESTIDS = frozenset({
    'byline',
    'byline-new',
    'byline-block',
    'timestamp',
    'topic-list',
    'links-block',
    'tag-list',
    'tags-list',
    'share-tools',
    'social-embed-consent',
    'media-credit',
    'related-topics',
    'more-on-this-story',
    'advertisement',
    'ad-slot',
    'ad-unit',
    'breadcrumb',
    'breadcrumbs',
    'newsletter-signup',
    'comments-section',
})

# Hosts per publisher
BBC_HOSTS = frozenset({
    'bbc.co.uk', 'www.bbc.co.uk', 'm.bbc.co.uk',
    'bbc.com', 'www.bbc.com', 'm.bbc.com',
})
CNA_HOSTS = frozenset({'channelnewsasia.com', 'www.channelnewsasia.com'})
OPENAI_HOSTS = frozenset({'openai.com', 'www.openai.com'})
OPENAI_DEV_HOSTS = frozenset({'developers.openai.com'})
MIT_NEWS_HOSTS = frozenset({'news.mit.edu'})
APPLE_HOSTS = frozenset({'apple.com', 'www.apple.com'})
ANDROID_AUTHORITY_HOSTS = frozenset({'androidauthority.com', 'www.androidauthority.com'})
DW_HOSTS = frozenset({'dw.com', 'www.dw.com', 'm.dw.com'})
NPR_HOSTS = frozenset({'npr.org', 'www.npr.org', 'text.npr.org'})
CONVERSABLE_HOSTS = frozenset({
    'conversableeconomist.com',
    'www.conversableeconomist.com',
    'conversableeconomist.blogspot.com',
})
LIBERTY_STREET_HOSTS = frozenset({'libertystreeteconomics.newyorkfed.org'})

_CHROME_SKIP_TAGS = frozenset({
    'nav', 'footer', 'aside', 'header', 'form', 'button', 'script', 'style', 'noscript', 'svg',
})

_BBC_CONTENT_COMPONENTS = frozenset({
    'text-block',
    'subheadline-block',
    'image-block',
    'unordered-list-block',
    'ordered-list-block',
    'quote-block',
})


def _norm_text(node_or_str) -> str:
    if isinstance(node_or_str, str):
        raw = node_or_str
    elif node_or_str is None:
        return ''
    else:
        raw = node_or_str.get_text(' ', strip=True)
    return _WS_RE.sub(' ', raw).strip()


def _is_decomposed(tag) -> bool:
    return tag is None or getattr(tag, 'decomposed', False) or tag.attrs is None


def _is_protected_root(tag, work) -> bool:
    if tag is None or tag is work or tag.name in ('html', 'body'):
        return True
    body = work.body
    if body is not None:
        children = [c for c in body.children if isinstance(c, Tag)]
        if len(children) == 1 and tag is children[0]:
            return True
    return False


def _decompose(tag, work) -> bool:
    if _is_decomposed(tag) or _is_protected_root(tag, work):
        return False
    tag.decompose()
    return True


def _decompose_all(scope, work, selectors, *, guard=None) -> None:
    if scope is None or _is_decomposed(scope):
        return
    for node in list(scope.select(', '.join(selectors))):
        if _is_decomposed(node) or _is_protected_root(node, work):
            continue
        if guard is not None and not guard(node):
            continue
        node.decompose()


def _norm_cmp(text: str) -> str:
    cleaned = _TITLE_PUNCT_RE.sub(' ', (text or '').strip().lower())
    cleaned = cleaned.replace('\u2018', "'").replace('\u2019', "'").replace('\u201c', '"').replace('\u201d', '"')
    return cleaned.strip(' \t\r\n-|–—:•')


def _is_dup_title(h1_text: str, page_title: str) -> bool:
    h = _norm_cmp(h1_text)
    t = _norm_cmp(page_title)
    if not h or not t or len(h) < 8:
        return False
    if h == t:
        return True
    parts = [p for p in (_norm_cmp(seg) for seg in _TITLE_SEP_RE.split(page_title or '')) if p]
    if parts and parts[0] == h:
        return True
    # Also handle "<headline> | Site" when title contains multiple separators
    if t.startswith(h) and len(t) > len(h) and t[len(h):len(h) + 3].lstrip()[:1] in ('-', '|', '–', '—', ':', '•'):
        return True
    return False


def _link_density(node) -> float:
    text = _norm_text(node)
    if not text:
        return 1.0
    if node.name == 'a' or node.find_parent('a') is not None:
        return 1.0
    linked = sum(len(_norm_text(a)) for a in node.find_all('a'))
    return linked / len(text)


def _is_substantive_prose(node) -> bool:
    """True when `node` contains real article prose rather than short nav/cards/chrome."""
    if _is_decomposed(node):
        return False
    for p in ([node] if node.name == 'p' else node.find_all('p')):
        if _is_decomposed(p):
            continue
        txt = _norm_text(p)
        if len(txt) >= 120 and _link_density(p) < 0.35:
            return True
    return False


def _preceding_tag_siblings(node) -> list[Tag]:
    out = []
    for sib in node.previous_siblings:
        if isinstance(sib, Tag) and not _is_decomposed(sib) and sib.name not in _CHROME_SKIP_TAGS:
            out.append(sib)
    return out


def _following_tag_siblings(node) -> list[Tag]:
    out = []
    for sib in node.next_siblings:
        if isinstance(sib, Tag) and not _is_decomposed(sib) and sib.name not in _CHROME_SKIP_TAGS:
            out.append(sib)
    return out


def _has_prose_after(node) -> bool:
    """Return True if any non-chrome sibling after `node` (at this level or ancestor level) has real prose."""
    cur = node
    while cur is not None and cur.name not in ('body', 'html', '[document]'):
        for sib in _following_tag_siblings(cur):
            if _is_substantive_prose(sib):
                return True
        cur = cur.parent
    return False


def _decompose_trailing_section_by_heading(
    work,
    heading_re: re.Pattern[str],
    *,
    heading_tags=('h2', 'h3', 'h4', 'h5', 'p', 'div', 'span'),
    protect_node=None,
    require_tail_match=None,
    allow_prose_in_section=False,
) -> None:
    """Remove a trailing widget section identified by an exact heading match.

    Safety guarantees:
    - Never removes protected roots (`body`, outer `<article>`/`<main>`).
    - Never removes a section when substantive prose follows it (protects mid-article sections).
    - If the heading shares a container with preceding article prose, only removes the
      heading and its trailing siblings rather than the shared container.
    """
    candidates = list(work.find_all(heading_tags))
    for heading in reversed(candidates):
        if _is_decomposed(heading) or _is_protected_root(heading, work):
            continue
        if protect_node is not None and protect_node(heading):
            continue
        # Avoid matching a big container <div> whose combined text happens to match;
        # require heading to have no nested block headings/paragraphs.
        if heading.name in ('div', 'span') and heading.find(['p', 'h1', 'h2', 'h3', 'h4', 'ul', 'ol', 'section', 'article']):
            continue
        text = _norm_text(heading)
        if not text or len(text) > 80 or not heading_re.match(text):
            continue

        # Walk up to find a dedicated wrapper (<section>/<div>) that does NOT contain
        # preceding article prose and is not a protected root.
        target = heading
        parent = heading.parent
        while parent is not None and not _is_protected_root(parent, work) and parent.name in ('section', 'div', 'aside', 'footer'):
            if protect_node is not None and protect_node(parent):
                break
            prev_sibs = _preceding_tag_siblings(target)
            if any(_is_substantive_prose(s) or s.find(['figure', 'blockquote']) for s in prev_sibs):
                break
            # Stop climbing if parent holds substantial text before target
            prev_text_len = sum(len(_norm_text(s)) for s in prev_sibs)
            if prev_text_len > 80:
                break
            target = parent
            parent = parent.parent

        # Ensure this block sits at the tail (no real article prose after it).
        if target is heading:
            trailing = _following_tag_siblings(heading)
            # Check no prose exists after this block's ancestors
            if _has_prose_after(heading.parent):
                continue
            if not allow_prose_in_section and any(_is_substantive_prose(s) for s in trailing):
                continue
            combined_tail = ' '.join(_norm_text(s) for s in trailing)
            if require_tail_match is not None and not require_tail_match(f'{text} {combined_tail}', [heading, *trailing]):
                continue
            for sib in trailing:
                if protect_node is None or not protect_node(sib):
                    _decompose(sib, work)
            _decompose(heading, work)
        else:
            if _has_prose_after(target):
                continue
            if not allow_prose_in_section:
                # Check if target itself has non-heading substantive prose inside (e.g. a real mid-article section)
                inner_ps = [p for p in target.find_all('p') if p is not heading and not _is_decomposed(p)]
                if any(len(_norm_text(p)) >= 140 and _link_density(p) < 0.35 for p in inner_ps):
                    continue
            if require_tail_match is not None and not require_tail_match(_norm_text(target), [target]):
                continue
            _decompose(target, work)


def _article_root(work):
    body = work.body or work
    children = [c for c in body.children if isinstance(c, Tag)]
    if len(children) == 1:
        return children[0]
    return body


# ---------------------------------------------------------------------------
# 1. BBC World (bbc.co.uk / bbc.com)
# ---------------------------------------------------------------------------

_BBC_REL_TIME_RE = re.compile(
    r'^(?:(?:Updated|Published|Posted)\s+)?(?:\d+\s+(?:second|minute|hour|day|week)s?\s+ago|just\s+now)$|'
    r'^(?:更新于\s*)?\d+\s*(?:秒|分钟|小时|天)前(?:更新)?$',
    re.I,
)
_BBC_BYLINE_LINE_RE = re.compile(
    r'^(?:By\s+[A-Z][^\n]{1,70}|Reporting\s+from\s+[^\n]{1,60}|[A-Z][A-Za-z\s.-]{1,40}\s+(?:correspondent|reporter|editor)(?:,\s*BBC(?:\s+News)?)?|BBC\s+News(?:\s*,\s*[A-Za-z\s]+)?)$'
)
_BBC_TAIL_HEADING_RE = re.compile(
    r'^(?:Related\s+topics|More\s+on\s+this\s+story|Related\s+Internet\s+Links|Top\s+Stories|Related|'
    r'Most\s+read|熱讀|热读|熱門內容|热门内容|更多短片)$',
    re.I,
)
_BBC_SKIP_LINK_RE = re.compile(
    r'^(?:Skip\s+.{1,40}\s+and\s+continue\s+reading|跳[過过].{1,30}[並并][繼继][續续](?:[閱阅][讀读])?)$',
    re.I,
)
_BBC_END_MARKER_RE = re.compile(
    r'^(?:End\s+of\s+.{1,40}|.{1,30}[結结]束)$',
    re.I,
)
_BBC_WIDGET_SELECTORS = (
    '.byline',
    '[class*="Byline"]',
    '[class*="Timestamp"]',
    '[class*="TopicList"]',
    '[class*="RelatedTopics"]',
    '[class*="MoreOnThisStory"]',
    '[class*="ShareTools"]',
    '.ssrcss-byline',
    '.bbc-byline',
)
_BBC_SIMORGH_PROMO_SELECTORS = (
    '[data-e2e="recommendations-heading"]',
    '[data-e2e="article-links-block"]',
    '[data-e2e="most-read"]',
    '[aria-labelledby="recommendations-heading"]',
    '[aria-labelledby="Most-Read"]',
    '[class*="SkipLinkWrapper_wrapper"]',
    '[class*="PromoList_promo"]',
)


def _in_bbc_content_block(node) -> bool:
    cur = node
    while cur is not None and getattr(cur, 'name', None):
        comp = cur.get('data-component') if cur.attrs else None
        if isinstance(comp, str) and comp.strip().lower() in _BBC_CONTENT_COMPONENTS:
            return True
        cur = cur.parent
    return False


def _has_bbc_content_descendant(node) -> bool:
    if _in_bbc_content_block(node):
        return True
    for child in node.find_all(attrs={'data-component': True}):
        comp = child.get('data-component')
        if isinstance(comp, str) and comp.strip().lower() in _BBC_CONTENT_COMPONENTS:
            return True
    return False


def _clean_bbc(work, title: str = '') -> None:
    _decompose_all(work, work, _BBC_WIDGET_SELECTORS, guard=lambda n: not _has_bbc_content_descendant(n))
    _decompose_all(
        work,
        work,
        _BBC_SIMORGH_PROMO_SELECTORS,
        guard=lambda n: not _has_bbc_content_descendant(n) and not _is_substantive_prose(n),
    )

    # Defensive fallback for BBC Simorgh skip-wrapped promo/recommendations/most-read blocks
    # even if CSS module class names or data-e2e attributes change.
    for link in list(work.find_all('a')):
        if _is_decomposed(link) or _in_bbc_content_block(link):
            continue
        link_txt = _norm_text(link)
        if not link_txt or not _BBC_SKIP_LINK_RE.match(link_txt):
            continue
        href = (link.get('href') or '').strip()
        target = None
        cur = link.parent
        while cur is not None and not _is_protected_root(cur, work) and cur.name in ('div', 'section', 'aside'):
            if _has_bbc_content_descendant(cur) or _is_substantive_prose(cur):
                break
            has_end = (
                bool(cur.find(id=re.compile(r'^end-of-', re.I)))
                or (href.startswith('#') and len(href) > 1 and bool(cur.find(id=href[1:])))
                or any(
                    _BBC_END_MARKER_RE.match(_norm_text(p))
                    for p in cur.find_all(['p', 'span', 'div'])
                    if not p.find(['p', 'ul', 'ol']) and len(_norm_text(p)) <= 48
                )
            )
            if has_end:
                target = cur
                if cur.name == 'section':
                    break
            cur = cur.parent
        if target is not None:
            _decompose(target, work)

    # Remove duplicate leading <h1> matching page <title> outside content blocks.
    if title:
        for h1 in list(work.find_all('h1')):
            if _is_decomposed(h1) or _is_protected_root(h1, work) or _in_bbc_content_block(h1):
                continue
            if _is_dup_title(_norm_text(h1), title):
                _decompose(h1, work)

    # Remove standalone <time> / relative timestamp elements, never stripping <time>
    # embedded inside a multi-word prose sentence.
    for time_el in list(work.find_all('time')):
        if _is_decomposed(time_el) or _in_bbc_content_block(time_el):
            continue
        parent = time_el.parent
        if parent is not None and parent.name in ('p', 'li', 'blockquote', 'figcaption'):
            parent_text = _norm_text(parent)
            time_text = _norm_text(time_el)
            if parent_text == time_text or _BBC_REL_TIME_RE.match(parent_text):
                _decompose(parent, work)
        else:
            _decompose(time_el, work)

    # Remove standalone relative time or author/correspondent lines outside content blocks
    # appearing before the first substantive prose paragraph.
    seen_prose = False
    for el in list(work.find_all(['p', 'div', 'span'])):
        if _is_decomposed(el) or _is_protected_root(el, work) or _has_bbc_content_descendant(el):
            continue
        if el.find(['p', 'h1', 'h2', 'h3', 'figure', 'img', 'ul', 'ol', 'blockquote']):
            continue
        txt = _norm_text(el)
        if not txt:
            continue
        if len(txt) >= 120 and _link_density(el) < 0.35:
            seen_prose = True
            continue
        if _BBC_REL_TIME_RE.match(txt):
            _decompose(el, work)
            continue
        if not seen_prose and len(txt) <= 100 and _BBC_BYLINE_LINE_RE.match(txt):
            _decompose(el, work)

    _decompose_trailing_section_by_heading(
        work,
        _BBC_TAIL_HEADING_RE,
        protect_node=_has_bbc_content_descendant,
    )


# ---------------------------------------------------------------------------
# 2. CNA World (channelnewsasia.com)
# ---------------------------------------------------------------------------

# Known CNA Drupal article widgets (scoped to recognized CNA article templates so
# generic/unrecognized layouts fall back to generic extraction).
CNA_WIDGETS = (
    'section.block-ad-entity',
    'section.block--type-subscription-cta-block',
    'section.block-field-blocktaxonomy-termcategoryfield-newsletter',
    'section.cia-widget-block-grid',
    'section.block-mc-fast-button',
    'section.block-field-blocknodearticlefield-source',
    'section.block-field-blocknodearticlefield-category',
    'section.block-field-blocknodearticlefield-summary',
    'section.block-field-blocknodearticletitle',
    'section.block-field-blocknodearticlefield-related-topics',
    'section.block-field-blocknodearticlefield-tags',
    'div.source__block',
    'div.content-detail__category',
    'div.content-detail__description',
    'div.content-detail__standfirst',
    'div.content-detail__social',
    'div.article__summary',
    'div.article__timestamp',
    'div.article__publish-date',
    'div.article-tags',
    'div.related-topics',
    'h1.h1--page-title',
    'h1.content-detail__title',
    '.h1__category',
    '.article-category',
    '.outbrain',
    '.taboola',
    '[class*="outbrain"]',
    '[class*="taboola"]',
    'div.google-preferred__button-wrapper',
    'div.article__read-full-story-wrapper',
    'div.fast-button__wrapper',
    '.block-field-blocknodearticlefield-content div.in-article-games',
    '.block-field-blocknodearticlefield-content div.referenced-card',
)

_CNA_SECTIONS = frozenset({
    'world', 'asia', 'singapore', 'business', 'east asia', 'commentary',
    'sustainability', 'cna insider', 'today', 'sport', 'lifestyle',
    '世界', '亚洲', '新加坡', '商业', '评论',
})
_CNA_SOURCE_TAIL_RE = re.compile(r'^Source\s*:\s*[^\n]{1,120}$', re.I)


def _in_cna_body_content(node) -> bool:
    cur = node
    while cur is not None and getattr(cur, 'name', None):
        classes = set(cur.get('class') or []) if cur.attrs else set()
        if classes & {'block-field-blocknodearticlefield-content', 'text-long'}:
            return True
        cur = cur.parent
    return False


def _clean_cna(work, title: str = '') -> None:
    article = work.select_one('article.node--article-content, main.content-detail, div.content-detail')
    if article is None:
        return

    _decompose_all(article, work, CNA_WIDGETS)

    # First real body paragraph for duplicate-lead detection
    first_body_p = ''
    content_scope = article.select_one('.block-field-blocknodearticlefield-content, .text-long')
    if content_scope is not None:
        for p in content_scope.find_all('p'):
            txt = _norm_text(p)
            if len(txt) >= 40:
                first_body_p = _norm_cmp(txt)
                break

    # Remove leading section breadcrumb, duplicate <h1>, and duplicate standfirst/summary
    # appearing outside the main article body container.
    for el in list(article.find_all(['h1', 'p', 'div', 'span', 'a'])):
        if _is_decomposed(el) or _is_protected_root(el, work) or _in_cna_body_content(el):
            continue
        if el.find(['figure', 'img', 'blockquote', 'h2', 'h3']):
            continue
        txt = _norm_text(el)
        if not txt:
            continue
        if el.name == 'h1':
            if not title or _is_dup_title(txt, title):
                _decompose(el, work)
            continue
        if len(txt) <= 30 and txt.lower() in _CNA_SECTIONS and not el.find('p'):
            _decompose(el, work)
            continue
        if first_body_p and el.name in ('p', 'div') and len(txt) >= 40 and len(txt) <= 400:
            norm_el = _norm_cmp(txt)
            if norm_el and (norm_el == first_body_p or first_body_p.startswith(norm_el[:80]) or norm_el.startswith(first_body_p[:80])):
                _decompose(el, work)

    # Remove trailing bare `Source: Reuters/...` credit block at the very end of the article.
    tail_candidates = [
        el for el in article.find_all(['p', 'div', 'section'])
        if not _is_decomposed(el) and not _is_protected_root(el, work)
        and not el.find(['p', 'figure', 'img', 'h2', 'h3', 'ul', 'ol'])
        and _norm_text(el)
    ]
    if tail_candidates:
        last_el = tail_candidates[-1]
        if _CNA_SOURCE_TAIL_RE.match(_norm_text(last_el)):
            _decompose(last_el, work)


# ---------------------------------------------------------------------------
# 3. OpenAI Blog (openai.com)
# ---------------------------------------------------------------------------

_OPENAI_DATE_RE = re.compile(
    r'^(?:(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|'
    r'Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},?\s+\d{4}|'
    r'\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|'
    r'Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{4}|'
    r'\d{4}-\d{2}-\d{2}|\d{4}年\d{1,2}月\d{1,2}日)$',
    re.I,
)
_OPENAI_ACTION_RE = re.compile(
    r'^(?:Share|Copy\s+link|Listen\s+to\s+article|Share\s+article|Listen)$',
    re.I,
)
_OPENAI_KEEP_READING_RE = re.compile(
    r'^(?:Keep\s+reading|More\s+from\s+OpenAI|Related\s+(?:articles|posts|research|stories))$',
    re.I,
)
_OPENAI_CATEGORY_WORDS = frozenset({
    'research', 'publication', 'safety', 'alignment', 'safety & alignment', 'safety and alignment',
    'product', 'company', 'global affairs', 'engineering', 'announcements', 'announcement',
    'release', 'releases', 'community', 'security', 'policy', 'milestone', 'milestones',
    'researchpublicationsafety', 'researchpublication',
})
_OPENAI_WIDGET_SELECTORS = (
    '.keep-reading',
    '[class*="keep-reading"]',
    '[data-testid="keep-reading"]',
    '.related-posts',
    '.article-meta-bar',
    '.post-tags',
)


def _looks_like_openai_tag_bar(el: Tag) -> bool:
    txt = _norm_text(el)
    if not txt or len(txt) > 120:
        return False
    if any(ch in txt for ch in ('.', '?', '!', '。', '？', '！')):
        return False
    if el.find(['p', 'h1', 'h2', 'h3', 'figure', 'img', 'blockquote', 'pre']):
        return False
    # Multiple adjacent short category links or spans (often concatenated with no whitespace)
    links = [a for a in el.find_all('a') if _norm_text(a)]
    if len(links) >= 2:
        joined_links = _WS_RE.sub('', ''.join(_norm_text(a) for a in links))
        joined_all = _WS_RE.sub('', txt)
        if joined_links == joined_all and all(len(_norm_text(a)) <= 35 for a in links):
            return True
    spans = [s for s in el.find_all('span') if _norm_text(s) and not s.find('span')]
    if len(spans) >= 2:
        joined_spans = _WS_RE.sub('', ''.join(_norm_text(s) for s in spans))
        joined_all = _WS_RE.sub('', txt)
        if joined_spans == joined_all and all(len(_norm_text(s)) <= 35 for s in spans):
            if any(_norm_text(s).lower() in _OPENAI_CATEGORY_WORDS for s in spans):
                return True
    # Single concatenated tag string without spaces (e.g. "ResearchPublicationSafety & Alignment")
    low = txt.lower()
    if low in _OPENAI_CATEGORY_WORDS:
        return True
    matched_tokens = sum(1 for tok in ('research', 'publication', 'safety', 'alignment', 'product', 'company', 'engineering', 'global affairs', 'security') if tok in low)
    if matched_tokens >= 2 and len(txt) <= 80:
        return True
    return False


def _clean_openai(work, title: str = '') -> None:
    _decompose_all(work, work, _OPENAI_WIDGET_SELECTORS, guard=lambda n: not _is_substantive_prose(n))

    # 1) Strip leading header metadata before the first substantive prose paragraph:
    #    published date, concatenated category tag bar, share/listen actions, and duplicate <h1>.
    removed_hero_meta = False
    leading_h1s: list[Tag] = []
    for el in list(work.find_all(['time', 'div', 'ul', 'p', 'span', 'h1'])):
        if _is_decomposed(el) or _is_protected_root(el, work):
            continue
        # Stop scanning header metadata once we reach the main body prose.
        if el.name == 'p' and len(_norm_text(el)) >= 100 and _link_density(el) < 0.35:
            break
        if el.name == 'time':
            if not (el.parent and el.parent.name == 'p' and len(_norm_text(el.parent)) > len(_norm_text(el)) + 10):
                _decompose(el, work)
                removed_hero_meta = True
            continue
        if el.name == 'h1':
            if _is_dup_title(_norm_text(el), title):
                _decompose(el, work)
            else:
                leading_h1s.append(el)
            continue
        if el.name in ('div', 'ul', 'p', 'span'):
            if _looks_like_openai_tag_bar(el):
                _decompose(el, work)
                removed_hero_meta = True
                continue
            if not el.find(['p', 'h1', 'h2', 'h3', 'figure', 'img', 'ul', 'ol', 'blockquote', 'pre']):
                txt = _norm_text(el)
                if _OPENAI_DATE_RE.match(txt) or _OPENAI_ACTION_RE.match(txt):
                    _decompose(el, work)
                    removed_hero_meta = True

    if removed_hero_meta:
        for h1 in leading_h1s:
            _decompose(h1, work)

    # 2) Strip trailing `Keep reading` / `View all` recommendation cards (including their cover images).
    _decompose_trailing_section_by_heading(
        work,
        _OPENAI_KEEP_READING_RE,
        allow_prose_in_section=False,
    )

    # Also catch a trailing recommendation block marked solely by a `View all` link alongside cards.
    for link in reversed(list(work.find_all('a'))):
        if _is_decomposed(link):
            continue
        if _norm_text(link).lower() != 'view all':
            continue
        container = link.parent
        while container is not None and not _is_protected_root(container, work):
            if container.name in ('section', 'div') and len(container.find_all('a')) >= 2 and not _is_substantive_prose(container):
                if not _has_prose_after(container):
                    _decompose(container, work)
                break
            container = container.parent


# ---------------------------------------------------------------------------
# 4. MIT News AI (news.mit.edu)
# ---------------------------------------------------------------------------

_MIT_DOWNLOAD_RE = re.compile(r'^(?:[↓⬇]\s*)?Download\s+image$', re.I)
_MIT_TAIL_RELATED_RE = re.compile(
    r'^(?:Related|Related\s+(?:Articles|News|Topics|Stories)|Topics|More\s+from\s+MIT\s+News)$',
    re.I,
)
_MIT_PRESS_HEADING_RE = re.compile(
    r'^(?:Press\s+Inquiries|Media\s+Contacts?|Press\s+Contacts?|Media\s+Inquiries)$',
    re.I,
)
_MIT_PRESS_CUE_RE = re.compile(
    r'(?:@mit\.edu|\b617[-\s.]?253[-\s.]?\d{4}\b|\bMIT\s+News\s+Office\b|\bMedia\s+Relations\b)',
    re.I,
)
_MIT_TERMS_RE = re.compile(r'^\*?\s*Terms\s+of\s+use\s*:', re.I)
_MIT_WIDGET_SELECTORS = (
    '.news-article--media--gallery--item--download',
    '.media-download',
    'a.download-image',
    '.news-article--press-inquiries',
    '.press-inquiries',
    '.media-contact',
    '.news-article--contact',
    '.field--name-field-media-contact',
    '.news-article--terms',
    '.media-terms',
    '.news-article--related',
    '.news-article--related-articles',
    '.related-articles',
    '.news-article--topics',
    '.news-article--tags',
    '.news-article--share',
    '.news-article--social',
)


def _clean_mit_news(work, title: str = '') -> None:
    _decompose_all(
        work,
        work,
        _MIT_WIDGET_SELECTORS,
        guard=lambda n: not _is_substantive_prose(n) and not n.find('figure'),
    )

    # Remove `↓ Download image` buttons/links without touching their sibling <img> or <figure>.
    for el in list(work.find_all(['a', 'span', 'div', 'p'])):
        if _is_decomposed(el) or _is_protected_root(el, work):
            continue
        if el.find(['img', 'figure', 'p', 'h2', 'h3']):
            continue
        if _MIT_DOWNLOAD_RE.match(_norm_text(el)):
            _decompose(el, work)

    # Remove trailing Related sections and Press Inquiries / Media contact blocks.
    _decompose_trailing_section_by_heading(work, _MIT_TAIL_RELATED_RE)
    _decompose_trailing_section_by_heading(
        work,
        _MIT_PRESS_HEADING_RE,
        require_tail_match=lambda txt, nodes: bool(_MIT_PRESS_CUE_RE.search(txt)) or (
            len(txt) <= 300 and not any(_is_substantive_prose(n) for n in nodes)
        ),
        allow_prose_in_section=False,
    )

    # Remove standalone trailing press contact / terms-of-use boilerplate blocks at the very tail.
    for el in reversed(list(work.find_all(['div', 'section', 'p']))):
        if _is_decomposed(el) or _is_protected_root(el, work):
            continue
        if el.find(['figure', 'img', 'h2', 'h3']):
            continue
        if _has_prose_after(el):
            continue
        txt = _norm_text(el)
        if not txt or len(txt) > 400:
            continue
        if _MIT_TERMS_RE.match(txt) or (len(txt) <= 260 and _MIT_PRESS_CUE_RE.search(txt) and not _is_substantive_prose(el)):
            _decompose(el, work)


# ---------------------------------------------------------------------------
# 5. Apple Newsroom (apple.com/newsroom)
# ---------------------------------------------------------------------------

_APPLE_PRESS_HEADING_RE = re.compile(
    r'^(?:Press\s+Contacts?|Media\s+Contacts?|Apple\s+Media\s+Helpline)$',
    re.I,
)
_APPLE_PRESS_CUE_RE = re.compile(
    r'(?:@apple\.com|\bApple\s+Media\s+Helpline\b)',
    re.I,
)
_APPLE_SHARE_DOWNLOAD_RE = re.compile(
    r'^(?:Share(?:\s+article)?|Copy\s+link|Download\s+all\s+images|Download\s+media\s+assets|Media\s+assets)$',
    re.I,
)
_APPLE_WIDGET_SELECTORS = (
    '.presscontacts',
    '.section-presscontacts',
    '.nr-presscontacts',
    'section.press-contacts',
    '.press-contacts',
    '.article-press-contacts',
    '.media-helpline',
    '.presscontacts-container',
    '[data-analytics-section="press contacts"]',
    '.share-sheet',
    '.sharesheet',
    '.component-share',
    '.nr-share',
    '.article-share',
    '[data-analytics-section="share"]',
    '.download-assets',
    '.media-assets',
    '.press-assets',
    '.component-download',
    '.asset-download',
    '.images-download',
    '.nr-download',
    '.section-download',
)


def _clean_apple_newsroom(work, title: str = '') -> None:
    _decompose_all(
        work,
        work,
        _APPLE_WIDGET_SELECTORS,
        guard=lambda n: not _is_substantive_prose(n),
    )

    # Remove standalone Share / Download all images chrome links/bars (never product figures).
    for el in list(work.find_all(['a', 'span', 'div', 'p', 'ul'])):
        if _is_decomposed(el) or _is_protected_root(el, work):
            continue
        if el.find(['img', 'figure', 'h2', 'h3']):
            continue
        txt = _norm_text(el)
        if txt and len(txt) <= 60 and _APPLE_SHARE_DOWNLOAD_RE.match(txt):
            _decompose(el, work)

    # Remove trailing Press Contacts / @apple.com sections.
    _decompose_trailing_section_by_heading(
        work,
        _APPLE_PRESS_HEADING_RE,
        require_tail_match=lambda txt, nodes: bool(_APPLE_PRESS_CUE_RE.search(txt)) or (
            len(txt) <= 300 and not any(_is_substantive_prose(n) for n in nodes)
        ),
        allow_prose_in_section=False,
    )

    # Standalone trailing Apple Media Helpline / @apple.com contact line(s) at the very tail.
    for el in reversed(list(work.find_all(['div', 'section', 'p']))):
        if _is_decomposed(el) or _is_protected_root(el, work):
            continue
        if el.find(['img', 'figure', 'h2', 'h3']):
            continue
        if _has_prose_after(el):
            continue
        txt = _norm_text(el)
        if txt and len(txt) <= 260 and _APPLE_PRESS_CUE_RE.search(txt) and not _is_substantive_prose(el):
            _decompose(el, work)


# ---------------------------------------------------------------------------
# 6. Android Authority (androidauthority.com)
# ---------------------------------------------------------------------------

_AA_AFFILIATE_RE = re.compile(
    r'(?:affiliate\s+links?|earn\s+(?:an?\s+)?(?:affiliate\s+)?commission|commission\s+when\s+you\s+(?:buy|purchase))',
    re.I,
)
_AA_AFFILIATE_FRAMING_RE = re.compile(
    r'(?:Android\s+Authority|may\s+earn|our\s+links|links\s+on\s+our\s+site|no\s+extra\s+cost|click\s+a\s+link|learn\s+more)',
    re.I,
)
_AA_COMMENTS_HEADING_RE = re.compile(
    r'^(?:Comments|Conversation|Join\s+the\s+conversation)$',
    re.I,
)
_AA_COMMENTS_PROMPT_RE = re.compile(
    r'(?:read\s+what\s+readers\s+are\s+saying|leave\s+your\s+own|start\s+a\s+conversation|'
    r'view\s+comments|log\s*in\s+to\s+comment|sign\s*in\s+to\s+comment|post\s+a\s+comment|'
    r'阅读读者的评论|发表你的看法)',
    re.I,
)
_AA_GOOGLE_FAV_RE = re.compile(
    r'(?:get\s+more\s+android\s+authority\s+in\s+google|add\s+to\s+favorites)',
    re.I,
)
_AA_TIMESTAMP_LINE_RE = re.compile(
    r'(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},\s+\d{4}\s*[—–\-]\s*\d{1,2}:\d{2}\s*(?:AM|PM)\b',
    re.I,
)
_AA_WIDGET_SELECTORS = (
    '.affiliate-disclosure',
    '.aa-affiliate-disclosure',
    '[class*="affiliate-disclosure"]',
    '[class*="affiliate_disclosure"]',
    '[data-testid="affiliate-disclosure"]',
    '.disclosure-banner',
    '.disclaimer-affiliate',
    '.breadcrumbs',
    '.breadcrumb',
    '.aa-breadcrumb',
    '.author-bar',
    '.author-meta',
    '.aa-byline',
    '.byline',
    '.post-meta',
    '.article-meta',
    '.author-info',
    '[class*="author-bar"]',
    '[class*="byline"]',
    '.comments-section',
    '#comments-section',
    '.aa-comments',
    '#comments',
    '.conversation-widget',
    '.openweb-comments',
    '.comments-prompt',
    '.spot-im',
    '[class*="comment-cta"]',
    '[class*="comments-cta"]',
    '[class*="conversation-banner"]',
    '[data-ad-type]',
)


def _is_aa_google_favorites_banner(node: Tag) -> bool:
    if _is_decomposed(node) or _is_substantive_prose(node):
        return False
    txt = _norm_text(node)
    if len(txt) > 140:
        return False
    imgs = node.find_all('img')
    has_fav_icon = any('google-favorites' in (im.get('src') or '').lower() for im in imgs)
    has_other_img = any('google-favorites' not in (im.get('src') or '').lower() for im in imgs)
    if has_other_img:
        return False
    if has_fav_icon:
        return True
    return bool(
        'android authority' in txt.lower()
        and 'google' in txt.lower()
        and 'favorites' in txt.lower()
        and _AA_GOOGLE_FAV_RE.search(txt)
    )


def _clean_android_authority(work, title: str = '') -> None:
    _decompose_all(work, work, _AA_WIDGET_SELECTORS, guard=lambda n: not _is_substantive_prose(n))

    # Strip Android Authority "Get more Android Authority in Google / Add to favorites" promo banners.
    for el in list(work.find_all(['div', 'section', 'p'])):
        if _is_decomposed(el) or _is_protected_root(el, work):
            continue
        if _is_aa_google_favorites_banner(el):
            _decompose(el, work)

    # Fallback header chrome cleaning when page did not isolate [data-content-wrapper="true"]:
    # remove duplicate <h1> + sibling standfirst, leading single-link category breadcrumb,
    # affiliate disclosure, and Gravatar/timestamp byline bar before body prose.
    for h1 in list(work.find_all('h1')):
        if _is_decomposed(h1) or _is_protected_root(h1, work):
            continue
        if title and _is_dup_title(_norm_text(h1), title):
            parent = h1.parent
            if parent is not None and not _is_protected_root(parent, work) and parent.name == 'div':
                siblings = [c for c in parent.children if isinstance(c, Tag) and c is not h1 and not _is_decomposed(c)]
                if (
                    len(siblings) == 1
                    and siblings[0].name in ('div', 'p')
                    and not siblings[0].find(['figure', 'img', 'h2', 'h3'])
                    and 10 <= len(_norm_text(siblings[0])) <= 240
                    and _has_prose_after(parent)
                ):
                    _decompose(siblings[0], work)
            _decompose(h1, work)

    prose_seen = 0
    for el in list(work.find_all(['p', 'div', 'ul', 'ol', 'span'])):
        if _is_decomposed(el) or _is_protected_root(el, work):
            continue
        txt = _norm_text(el)
        if not txt:
            continue
        if prose_seen < 1:
            # Leading byline bar containing author Gravatar avatar or timestamp line
            imgs = el.find_all('img')
            if (
                imgs
                and all(_is_avatar_img(im) for im in imgs)
                and not _is_substantive_prose(el)
                and len(txt) <= 180
                and (_AA_TIMESTAMP_LINE_RE.search(txt) or '•' in txt)
            ):
                _decompose(el, work)
                continue
        if el.find(['figure', 'img', 'h2', 'h3']):
            continue
        if prose_seen < 1:
            if not el.find('p') and len(txt) <= 350 and _AA_AFFILIATE_RE.search(txt) and _AA_AFFILIATE_FRAMING_RE.search(txt):
                _decompose(el, work)
                continue
            # Leading single-link category breadcrumb (e.g. <div class="e_oi"><a href="/mobile/">Mobile</a></div>)
            links = el.find_all('a')
            if (
                el.name == 'div'
                and len(links) == 1
                and len(txt) <= 32
                and _link_density(el) >= 0.9
                and not any(ch in txt for ch in '.!?')
                and not el.find('p')
            ):
                _decompose(el, work)
                continue
            # Leading breadcrumb list/bar of short links separated by '>' or '/'
            if el.name in ('ul', 'ol', 'div') and len(txt) <= 100 and len(links) >= 2 and _link_density(el) >= 0.7:
                if '>' in txt or '/' in txt or '›' in txt or '»' in txt or el.name in ('ul', 'ol'):
                    _decompose(el, work)
                    continue
        if el.name == 'p' and len(txt) >= 100 and _link_density(el) < 0.35:
            prose_seen += 1
            if prose_seen >= 2:
                break

    # Remove trailing Comments / Conversation prompt block.
    _decompose_trailing_section_by_heading(
        work,
        _AA_COMMENTS_HEADING_RE,
        require_tail_match=lambda txt, _nodes: bool(_AA_COMMENTS_PROMPT_RE.search(txt)) or len(txt) <= 180,
    )
    for el in reversed(list(work.find_all(['div', 'section', 'p']))):
        if _is_decomposed(el) or _is_protected_root(el, work):
            continue
        if el.find(['figure', 'img', 'h2', 'h3']):
            continue
        if _has_prose_after(el):
            continue
        txt = _norm_text(el)
        if txt and len(txt) <= 200 and _AA_COMMENTS_PROMPT_RE.search(txt):
            _decompose(el, work)

    # Remove trailing category/brand tag pill bar (e.g. "Deals Deals TCL", "News Phone Case Samsung Galaxy S27").
    for el in list(work.find_all(['div', 'ul'])):
        if _is_decomposed(el) or _is_protected_root(el, work):
            continue
        if el.find(['p', 'figure', 'img', 'h2', 'h3']):
            continue
        if _has_prose_after(el):
            continue
        txt = _norm_text(el)
        links = [a for a in el.find_all('a') if _norm_text(a)]
        if (
            txt
            and len(txt) <= 120
            and len(links) >= 2
            and _link_density(el) >= 0.85
            and all(len(_norm_text(a)) <= 35 for a in links)
            and not any(ch in txt for ch in '.!?')
        ):
            _decompose(el, work)


# ---------------------------------------------------------------------------
# 7. DW World / DW 中文 (dw.com)
# ---------------------------------------------------------------------------

_DW_AD_EXACT_RE = re.compile(r'^(?:Advertisement|广告|Anzeige)$', re.I)
_DW_ORIG_LANG_RE = re.compile(
    r'^(?:This\s+(?:article|report|story)\s+was\s+originally\s+(?:written|published)\s+in\s+[A-Za-z]+(?:\s+and\s+[^.]{1,80})?\.?|'
    r'本文最初以[\u4e00-\u9fff]{1,8}撰写[。.]?)$',
    re.I,
)
_DW_DATA_URL_RE = re.compile(r'^https://static\.dw\.com/image/(\d{1,12})_\$\{formatId\}\.jpg$')
_DW_SHORT_LINK_RE = re.compile(r'^https?://p\.dw\.com/p/[A-Za-z0-9_-]{3,20}/?$', re.I)
_DW_GOOGLE_PREF_RE = re.compile(r'^将德国之声设置为\s*Google\s*的首选消息源[。.]?$', re.I)
_DW_ZH_SOCIAL_RE = re.compile(
    r'^(?:DW|德国之声)中文有\s*(?:Instagram|Facebook|YouTube|X|Threads)[！!].{0,120}$',
    re.I,
)
_DW_ZH_COPYRIGHT_RE = re.compile(r'^©?\s*(?:\d{4}\s*年)?\s*德国之声版权声明\s*[：:]')
_DW_WIDGET_SELECTORS = (
    '.advertisement',
    '.ad-container',
    '.ad-wrapper',
    '.ad-slot',
    '.dw-ad',
    '[class*="ad-placeholder"]',
    '[data-ad]',
    '[data-ad-slot]',
    '.article-translation-note',
    '.original-language-note',
)


def _expand_dw_lazy_images(work) -> None:
    """Safely expand DW template lazy-load <img data-url="https://static.dw.com/image/<id>_${formatId}.jpg">."""
    for img in list(work.find_all('img')):
        if _is_decomposed(img):
            continue
        data_url = (img.get('data-url') or '').strip()
        if not data_url:
            continue
        match = _DW_DATA_URL_RE.fullmatch(data_url)
        if not match:
            continue
        has_existing = any(
            (img.get(attr) or '').strip().startswith(('http://', 'https://'))
            for attr in ('data-src', 'data-actualsrc', 'data-original', 'data-lazy-src', 'srcset', 'data-srcset', 'src')
        )
        if not has_existing:
            img['src'] = f'https://static.dw.com/image/{match.group(1)}_605.jpg'


def _clean_dw(work, title: str = '') -> None:
    _expand_dw_lazy_images(work)
    _decompose_all(work, work, _DW_WIDGET_SELECTORS, guard=lambda n: not _is_substantive_prose(n))

    # Remove exact-text `Advertisement` / `广告`, standalone DW short links (`https://p.dw.com/p/...`),
    # and Google preferred-source promo banners (never touching prose containing those words).
    for el in list(work.find_all(['div', 'section', 'p', 'span', 'aside'])):
        if _is_decomposed(el) or _is_protected_root(el, work):
            continue
        if el.find(['img', 'figure', 'h2', 'h3', 'blockquote', 'p']):
            continue
        txt = _norm_text(el)
        if _DW_AD_EXACT_RE.match(txt) or _DW_SHORT_LINK_RE.match(txt) or _DW_GOOGLE_PREF_RE.match(txt):
            _decompose(el, work)

    # Remove trailing notices at the very tail: original-language notice, DW Chinese social promo,
    # and DW Chinese copyright disclaimer (never stripping mid-article prose).
    for el in reversed(list(work.find_all(['p', 'div', 'span', 'em', 'i']))):
        if _is_decomposed(el) or _is_protected_root(el, work):
            continue
        if el.find(['img', 'figure', 'h2', 'h3', 'p']):
            continue
        if _has_prose_after(el):
            continue
        txt = _norm_text(el)
        if not txt or len(txt) > 260:
            continue
        if (
            (len(txt) <= 220 and _DW_ORIG_LANG_RE.match(txt))
            or _DW_ZH_SOCIAL_RE.match(txt)
            or _DW_ZH_COPYRIGHT_RE.match(txt)
        ):
            _decompose(el, work)


# ---------------------------------------------------------------------------
# 8. NPR World (npr.org)
# ---------------------------------------------------------------------------

_NPR_WIDGET_SELECTORS = (
    '.podcast-tools',
    '[class*="podcast-tools"]',
    '.sharepop',
    '[class*="sharepop"]',
    '.slug-wrap',
    '.slug',
    '.story-slug',
    'h3.slug',
    '.breadcrumb',
    '.breadcrumbs',
    '.storytitle',
    '.story-header h1',
    '.story-meta',
    '.story-meta-one',
    '.story-meta-two',
    '.dateblock',
    '.byline-container',
    '.byline',
    '.byline__name',
    '#storybyline',
    '.story-byline',
    '.dateline',
    '#headlineaudio',
    '.audio-module',
    '[class*="audio-module"]',
    '.bucketwrap.audio',
    '.bucketwrap.resaudio',
    '.bucketwrap.internallink',
    '.share-tools',
    '.story-tools',
    '.social-wrap',
    '.story-actions',
    '.npr-share',
    '.tags',
    '.transcript-link',
    '.enlarge-options',
    '.enlarge_measure',
    '.toggle-caption',
    '.hide-caption',
)

_NPR_NEWSLETTER_INTRO_RE = re.compile(
    r'^(?:(?:Good\s+(?:morning|afternoon|evening)|Happy\s+\w+|Welcome(?:\s+back)?|Hello|Hi)[\s,.!—–-]{1,6})?'
    r"(?:You(?:'|\u2019|\s+a)re|You\s+are)\s+reading\s+the\s+[^.!?\n]{1,60}?\bnewsletter\b"
    r"[\s\S]{0,220}?\b(?:Subscribe|Sign\s+up)\b[\s\S]{0,160}?\b(?:inbox|podcast|delivered)\b",
    re.I,
)

_NPR_PODCAST_PLATFORMS = frozenset({
    'npr app',
    'npr one',
    'apple podcasts',
    'spotify',
    'amazon music',
    'iheart radio',
    'iheartradio',
    'pocket casts',
    'overcast',
    'youtube music',
    'rss link',
    'rss',
})


def _npr_has_prose_before(el, work) -> bool:
    story = el.find_parent(id='storytext') or work.body or work
    for prev in el.find_all_previous(['p', 'h2', 'h3', 'blockquote']):
        if _is_decomposed(prev):
            continue
        if prev is story or story not in prev.parents:
            continue
        if prev.name in ('h2', 'h3'):
            return True
        if len(_norm_text(prev)) >= 120:
            return True
    return False


def _clean_npr(work, title: str = '') -> None:
    _decompose_all(
        work,
        work,
        _NPR_WIDGET_SELECTORS,
        guard=lambda n: 'image' not in (n.get('class') or []) and not _is_substantive_prose(n),
    )

    # Remove duplicate <h1> at the top matching <title> if not already inside .storytitle.
    for h1 in list(work.find_all('h1')):
        if _is_decomposed(h1) or _is_protected_root(h1, work):
            continue
        if _is_dup_title(_norm_text(h1), title):
            _decompose(h1, work)

    # Defensive fallback: drop a leading podcast-platform subscription list even if NPR renames .podcast-tools/.sharepop.
    for lst in list(work.find_all(['ul', 'ol'])):
        if _is_decomposed(lst) or _is_protected_root(lst, work):
            continue
        if lst.find(['img', 'figure']):
            continue
        if _npr_has_prose_before(lst, work):
            break
        items = [_norm_text(li) for li in lst.find_all('li', recursive=False)]
        items = [t for t in items if t]
        if 3 <= len(items) <= 10 and all(len(t) <= 40 for t in items):
            matches = sum(1 for t in items if t.lower() in _NPR_PODCAST_PLATFORMS)
            if matches >= 3 and matches * 2 >= len(items):
                _decompose(lst, work)

    # Remove leading Up First / NPR newsletter subscription intro paragraph before article prose.
    for p in list(work.find_all('p')):
        if _is_decomposed(p) or _is_protected_root(p, work):
            continue
        if p.find(['img', 'figure']):
            continue
        if _npr_has_prose_before(p, work):
            break
        txt = _norm_text(p)
        if txt and len(txt) <= 320 and _NPR_NEWSLETTER_INTRO_RE.match(txt):
            _decompose(p, work)


# ---------------------------------------------------------------------------
# 9. Conversable Economist & Liberty Street Economics
# ---------------------------------------------------------------------------

_ECON_POSTED_BY_RE = re.compile(
    r'^(?:Posted\s+by|Published\s+by|View\s+all\s+posts\s+by|由\s*\S+\s*发布)\b',
    re.I,
)
_ECON_COMMENTS_HEADING_RE = re.compile(
    r'^(?:Comments|Leave\s+a\s+(?:Reply|Comment)|Post\s+a\s+Comment|评论)$',
    re.I,
)
_ECON_COMMENTS_TAIL_RE = re.compile(
    r'^(?:Subscribe\s+to\s+(?:the\s+)?(?:post\s+)?comments(?:\s+feed(?:\s+for\s+this\s+post)?)?|'
    r'Post\s+a\s+Comment|No\s+comments\s*:?|Comments\s+are\s+closed\.?|'
    r'订阅本文的评论源)(?:\s*\([^)]*\))?\.?$',
    re.I,
)
_ECON_WIDGET_SELECTORS = (
    '.author-bio',
    '.author-box',
    '.author-info',
    '.author-card',
    '.entry-author',
    '.entry-author-info',
    '.post-author',
    '.wp-block-post-author',
    '.post-footer',
    '.post-footer-line',
    '.entry-footer',
    '.sharedaddy',
    '.jp-relatedposts',
    '.wpcnt',
    '#comments',
    '.comments-area',
    '.comment-respond',
    '#respond',
    '.comments',
    '.comment-feed',
    '.subscribe-to-comments',
    '.post-comments',
)


def _is_avatar_img(img: Tag) -> bool:
    src = (img.get('src') or img.get('data-src') or '').lower()
    classes = ' '.join(img.get('class') or []).lower()
    if 'gravatar.com' in src or 'avatar' in classes or 'avatar' in src:
        return True
    for key in ('width', 'height'):
        raw = str(img.get(key) or '').strip()
        if raw.isdigit() and int(raw) <= 120:
            return True
    return False


def _clean_econ_blog(work, title: str = '') -> None:
    _decompose_all(work, work, _ECON_WIDGET_SELECTORS, guard=lambda n: not _is_substantive_prose(n))

    # Remove trailing Comments / Subscribe to comments sections.
    _decompose_trailing_section_by_heading(
        work,
        _ECON_COMMENTS_HEADING_RE,
        require_tail_match=lambda txt, _nodes: (
            'subscribe' in txt.lower() or 'comment' in txt.lower() or 'reply' in txt.lower() or '评论' in txt
        ),
    )

    # Remove trailing standalone `Subscribe to comments` / `Posted by ...` author card + avatar.
    for el in reversed(list(work.find_all(['div', 'section', 'p', 'a']))):
        if _is_decomposed(el) or _is_protected_root(el, work):
            continue
        if _has_prose_after(el):
            continue
        if _is_substantive_prose(el):
            continue
        txt = _norm_text(el)
        if not txt or len(txt) > 300:
            continue
        imgs = el.find_all('img')
        has_chart_img = any(not _is_avatar_img(im) for im in imgs)
        if has_chart_img:
            continue
        if _ECON_COMMENTS_TAIL_RE.match(txt):
            _decompose(el, work)
            continue
        if _ECON_POSTED_BY_RE.match(txt):
            # Also drop an immediately adjacent Gravatar/avatar-only sibling if present
            for sib in (*_preceding_tag_siblings(el)[:1], *_following_tag_siblings(el)[:1]):
                sib_imgs = [sib] if sib.name == 'img' else sib.find_all('img')
                if sib_imgs and all(_is_avatar_img(im) for im in sib_imgs) and len(_norm_text(sib)) <= 60:
                    _decompose(sib, work)
            _decompose(el, work)


# ---------------------------------------------------------------------------
# Dispatcher called by `_drop_publisher_widgets`
# ---------------------------------------------------------------------------

def drop_site_noise(work, url: str, *, title: str = '') -> bool:
    """Run publisher-specific HTML DOM cleaner for supported item:840 W3b hosts.

    Returns True if a cleaner matched `url`, else False.
    """
    parts = urlsplit(url or '')
    host = (parts.hostname or '').lower()
    if host in BBC_HOSTS:
        _clean_bbc(work, title=title)
        return True
    if host in CNA_HOSTS:
        _clean_cna(work, title=title)
        return True
    if host in OPENAI_HOSTS:
        _clean_openai(work, title=title)
        return True
    if host in MIT_NEWS_HOSTS:
        _clean_mit_news(work, title=title)
        return True
    if host in APPLE_HOSTS and '/newsroom' in (parts.path or '').lower():
        _clean_apple_newsroom(work, title=title)
        return True
    if host in ANDROID_AUTHORITY_HOSTS:
        _clean_android_authority(work, title=title)
        return True
    if host in DW_HOSTS:
        _clean_dw(work, title=title)
        return True
    if host in NPR_HOSTS:
        _clean_npr(work, title=title)
        return True
    if host in CONVERSABLE_HOSTS or host in LIBERTY_STREET_HOSTS:
        _clean_econ_blog(work, title=title)
        return True
    return False

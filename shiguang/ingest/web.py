"""Feed sources (type "feed"): RSS 2.0 and Atom, which covers blogs, news sites and YouTube channels
(https://www.youtube.com/feeds/videos.xml?channel_id=…).

Entries are kept in tg.db (table `entry`) beside the Telegram messages, so they survive between
hourly runs; each entry's first image is cached under media/<source>/ like Telegram photos.
"""
import copy, hashlib, json, os, re, subprocess, sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from bs4 import BeautifulSoup
from shiguang.model import BEIJING
from shiguang.ingest import telegram, http

NS = {'atom': 'http://www.w3.org/2005/Atom', 'media': 'http://search.yahoo.com/mrss/',
      'media_https': 'https://search.yahoo.com/mrss/',
      'rdf': 'http://www.w3.org/1999/02/22-rdf-syntax-ns#', 'rss': 'http://purl.org/rss/1.0/',
      'dc': 'http://purl.org/dc/elements/1.1/', 'content': 'http://purl.org/rss/1.0/modules/content/'}
KEEP = 50   # newest entries taken from one fetch
MAX_RAW_CONTENT_BYTES = 200 * 1024  # 200 KB per-entry raw HTML hard cap when include_raw_html=True


_WP_RSS_TAIL_ON = re.compile(
    r'\s+(?:appeared\s+first|first\s+appeared)\s+on\s+(?P<site>[^\n!?。！？；;]{1,80}?)\s*\.?\s*$',
    re.I,
)
_WP_RSS_LEAD = re.compile(
    r'(?:^|(?<=[\s。！？；：…\]）】.!?,]))(?:The|This)\s+(?:post|article)\s+',
    re.I,
)
_WP_RSS_MORE_TAIL = re.compile(
    r'(^|[\s。！？；：…\]）】])(?:Read\s+the\s+rest\s+of\s+this\s+(?:entry|post|article)(?:\s*[»→…\.]{0,3})?'
    r'|(?:Continue\s+reading|Read\s+more)\s*[»→])\s*$',
    re.I,
)


def strip_wordpress_rss_footer(text):
    """Strip trailing WordPress/Yoast RSS English boilerplate without touching normal prose."""
    if not isinstance(text, str) or not text:
        return '' if text is None else text
    out = text.rstrip()
    m = _WP_RSS_TAIL_ON.search(out)
    if m:
        site = m.group('site').strip()
        if site and '. ' not in site and len(site.split()) <= 8:
            line_start = out.rfind('\n', 0, m.start()) + 1
            prefix = out[line_start:m.start()]
            leads = list(_WP_RSS_LEAD.finditer(prefix))
            if leads:
                lead = leads[-1]
                title = prefix[lead.end():].strip()
                if title and len(title) <= 300:
                    out = out[:line_start + lead.start()].rstrip()
    more = _WP_RSS_MORE_TAIL.search(out)
    if more:
        out = (out[:more.start()] + more.group(1)).rstrip()
    return out


def _text(markup):
    """Plain text of an HTML fragment, whitespace collapsed, capped."""
    text = BeautifulSoup(markup or '', 'html.parser').get_text(' ')
    return re.sub(r'\s+', ' ', text).strip()[:2000]


def _feed_body(markup):
    """Plain text of an RSS/Atom description with WordPress boilerplate stripped before capping."""
    text = BeautifulSoup(markup or '', 'html.parser').get_text(' ')
    text = re.sub(r'\s+', ' ', text).strip()
    return strip_wordpress_rss_footer(text)[:2000]


def _when(value, *, require_timezone=False):
    value = (value or '').strip()
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        try:
            moment = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
    if require_timezone and moment.tzinfo is None:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=BEIJING)).astimezone(BEIJING)


def _first_img(markup):
    tag = BeautifulSoup(markup or '', 'html.parser').find('img', src=True)
    return tag['src'] if tag else None


def _media_find(element, local_name):
    """Find a Media RSS element using either http:// or https:// search.yahoo.com/mrss/ namespace."""
    if element is None:
        return None
    found = element.find(f'media:{local_name}', NS)
    if found is not None:
        return found
    return element.find(f'media_https:{local_name}', NS)


def _media_findtext(element, local_name, default=''):
    node = _media_find(element, local_name)
    if node is None or node.text is None:
        return default
    return node.text


_CREDIT_TAGS = {'source', 'author', '{%s}creator' % NS['dc'], '{%s}source' % NS['dc'],
                *(f'{{{NS["atom"]}}}{tag}' for tag in ('source', 'author', 'contributor'))}


def _has_credit(element):
    # 只识别稿源或署名字段是否存在，不收集作者名、邮箱或链接；媒体图片署名不算稿源。
    return element is not None and any(child.tag in _CREDIT_TAGS for child in element)


def _bounded_raw_html(markup, max_bytes):
    """Return raw HTML unchanged when non-empty and within the UTF-8 byte cap; else None."""
    if not isinstance(markup, str) or not markup.strip():
        return None
    if len(markup.encode('utf-8')) > max_bytes:
        return None
    return markup


_XHTML_NS = '{http://www.w3.org/1999/xhtml}'


def _strip_xhtml_ns(elem):
    """Return a deep copy of elem with the default XHTML namespace stripped from tags/attrs."""
    clone = copy.deepcopy(elem)
    for node in clone.iter():
        if isinstance(node.tag, str) and node.tag.startswith(_XHTML_NS):
            node.tag = node.tag[len(_XHTML_NS):]
        for attr in list(node.attrib):
            if attr.startswith(_XHTML_NS):
                node.attrib[attr[len(_XHTML_NS):]] = node.attrib.pop(attr)
    return clone


def _atom_content_markup(entry):
    node = entry.find('atom:content', NS)
    if node is None:
        return ''
    if len(node):
        parts = []
        if node.text:
            parts.append(node.text)
        for child in node:
            parts.append(ET.tostring(_strip_xhtml_ns(child), encoding='unicode', method='html'))
        return ''.join(parts)
    if (node.text or '').strip():
        return node.text
    return ''


def parse(xml, *, with_publication=False, use_content_encoded=False, fallback_date=None,
          include_raw_html=False, max_raw_html_bytes=MAX_RAW_CONTENT_BYTES):
    """Entries of an RSS or Atom document: dict(id, ts, title, body, url, images), newest first.

    B1: Never reads RSS 2.0 ``content:encoded`` globally; only uses it when ``use_content_encoded=True``
    or as a fallback when ``description`` is empty.
    B3: When ``fallback_date`` is truthy (e.g. ``'article_meta_or_first_seen'``), entries missing a
    parseable date are retained with ``ts=None`` and ``needs_date_fallback=True`` instead of being
    dropped or stamped with ``now``.
    B6: When ``include_raw_html=True``, additionally preserves untruncated raw content HTML (preferring
    ``content:encoded`` / ``atom:content``) up to ``max_raw_html_bytes`` (default 200 KB) under key
    ``raw_html``; entries exceeding the cap omit ``raw_html``. When ``include_raw_html=False`` (default),
    behavior and output keys are completely unchanged.
    """
    root = ET.fromstring(xml)
    rdf = root.tag == '{%s}RDF' % NS['rdf']
    if (root.tag not in ('rss', '{%s}feed' % NS['atom'], '{%s}RDF' % NS['rdf'])
            or (root.tag == 'rss' and root.find('channel') is None)
            or (rdf and root.find('rss:channel', NS) is None)):
        raise ET.ParseError('not RSS/Atom')
    entries = []
    inherited_credit = with_publication and _has_credit(root.find('channel') if root.tag == 'rss' else root)
    if root.tag == '{%s}feed' % NS['atom']:
        for e in root.findall('atom:entry', NS):
            link = next((l.get('href') for l in e.findall('atom:link', NS) if l.get('rel', 'alternate') == 'alternate'), '')
            group = _media_find(e, 'group')
            atom_summary = e.findtext('atom:summary', '', NS)
            atom_content = _atom_content_markup(e) if include_raw_html else e.findtext('atom:content', '', NS)
            summary = (atom_content or atom_summary) if use_content_encoded else (atom_summary or atom_content)
            if group is not None and not summary:
                summary = _media_findtext(group, 'description', '')
            raw_html = None
            if include_raw_html:
                raw_candidate = atom_content if (atom_content or '').strip() else atom_summary
                raw_html = _bounded_raw_html(raw_candidate, max_raw_html_bytes)
            thumb = _media_find(group, 'thumbnail') if group is not None else None
            image = (thumb.get('url') if thumb is not None else _first_img(summary)) or (_first_img(raw_html) if raw_html else None)
            published = e.findtext('atom:published', '', NS)
            row = dict(id=e.findtext('atom:id', '', NS) or link, url=link,
                       ts=_when(published or e.findtext('atom:updated', '', NS)),
                       title=_text(e.findtext('atom:title', '', NS)), body=_feed_body(summary),
                       images=[image] if image else [])
            if raw_html is not None:
                row['raw_html'] = raw_html
            entries.append(row)
            if with_publication:
                entries[-1]['published_at_verified'] = _when(published, require_timezone=True) is not None
                entries[-1]['feed_attribution'] = inherited_credit or _has_credit(e)
    elif rdf:
        for e in root.findall('rss:item', NS):
            link = e.findtext('rss:link', '', NS).strip()
            rss_desc = e.findtext('rss:description', '', NS)
            rss_encoded = e.findtext('content:encoded', '', NS)
            description = (rss_encoded or rss_desc) if use_content_encoded else (rss_desc or rss_encoded)
            raw_html = None
            if include_raw_html:
                raw_candidate = rss_encoded if (rss_encoded or '').strip() else rss_desc
                raw_html = _bounded_raw_html(raw_candidate, max_raw_html_bytes)
            image = _first_img(description) or (_first_img(raw_html) if raw_html else None)
            row = dict(id=link or e.get('{%s}about' % NS['rdf'], ''), url=link,
                       ts=_when(e.findtext('dc:date', '', NS)),
                       title=_text(e.findtext('rss:title', '', NS)), body=_feed_body(description),
                       images=[image] if image else [])
            if raw_html is not None:
                row['raw_html'] = raw_html
            entries.append(row)
    else:
        for e in root.iter('item'):
            description = e.findtext('description', '')
            encoded = e.findtext('content:encoded', '', NS)
            if use_content_encoded and (encoded or '').strip():
                raw_body = encoded
            elif (description or '').strip():
                raw_body = description
            else:
                raw_body = encoded or description
            raw_html = None
            if include_raw_html:
                raw_candidate = encoded if (encoded or '').strip() else description
                raw_html = _bounded_raw_html(raw_candidate, max_raw_html_bytes)
            enclosure = next((x.get('url') for x in e.findall('enclosure') if (x.get('type') or '').startswith('image/')), None)
            media = _media_find(e, 'content')
            if media is None:
                media = _media_find(e, 'thumbnail')
            image = (
                enclosure
                or (media.get('url') if media is not None else None)
                or _first_img(raw_body)
                or (_first_img(raw_html) if raw_html else None)
            )
            link = e.findtext('link', '').strip()
            published = e.findtext('pubDate', '')
            row = dict(id=e.findtext('guid', '').strip() or link, url=link, ts=_when(published),
                       title=_text(e.findtext('title', '')), body=_feed_body(raw_body),
                       images=[image] if image else [])
            if raw_html is not None:
                row['raw_html'] = raw_html
            entries.append(row)
            if with_publication:
                entries[-1]['published_at_verified'] = _when(published, require_timezone=True) is not None
                entries[-1]['feed_attribution'] = inherited_credit or _has_credit(e)
    if fallback_date:
        kept = []
        for e in entries:
            if not (e['title'] or e['body']):
                continue
            if e['ts'] is None:
                e['needs_date_fallback'] = True
            kept.append(e)
        dated = sorted((e for e in kept if e['ts'] is not None), key=lambda e: e['ts'], reverse=True)
        undated = [e for e in kept if e['ts'] is None]
        return (dated + undated)[:KEEP]
    entries = [e for e in entries if e['ts'] and (e['title'] or e['body'])]
    return sorted(entries, key=lambda e: e['ts'], reverse=True)[:KEEP]


def ensure_table(db):
    db.execute("create table if not exists entry(source text, id text, ts text, title text, body text, url text,"
               " images text not null default '[]', primary key(source, id))")


def representation(db, source):
    """Versioned digest proves that the stored projection (including an empty feed) still exists."""
    rows = db.execute('select id,ts,title,body,url from entry where source=? order by id', (source,)).fetchall()
    return hashlib.sha256(json.dumps(['feed-v1', source, rows], ensure_ascii=False).encode()).hexdigest()


def fetch(db, sources, now, batch=None, *, download_media=True):
    """Fetch every feed source and store new entries; one broken feed never stops the rest."""
    ensure_table(db)
    floor = now - timedelta(days=telegram.MEDIA_DAYS)
    for s in sources:
        try:
            if batch:
                response = batch.get('feed', s['url'], signature=representation(db, s['id']))
                if response.status == 304:
                    batch.progress += 1
                    continue
                xml = response.body
            else:
                xml = subprocess.run(['curl', '--fail', '-sL', '-m', '25', '-A', 'Mozilla/5.0', s['url']],
                                     capture_output=True, check=True).stdout
            parsed = parse(xml)  # Complete validation before touching entries or validators.
            new = 0
            for e in parsed:
                key = hashlib.sha1(e['id'].encode()).hexdigest()[:12]
                stored = db.execute('select images from entry where source=? and id=?', (s['id'], e['id'])).fetchone()
                if stored and not batch:
                    continue
                urls = [u for u in e['images'] if u.startswith('https://')]
                image_args = dict(batch=batch, owner=('entry', s['id'], e['id']), image_at=e['ts']) if batch else {}
                images = telegram.download_images(s['id'], key, urls, **image_args) if e['ts'] >= floor and download_media else []
                cur = db.execute('insert or ignore into entry values(?,?,?,?,?,?,?)',
                           (s['id'], e['id'], e['ts'].isoformat(), e['title'], e['body'], e['url'], json.dumps(images)))
                new += cur.rowcount
                if stored and images:
                    db.execute('update entry set images=? where source=? and id=?', (json.dumps(images), s['id'], e['id']))
            if batch:
                batch.new += new
                batch.progress += 1
                batch.materialize('feed', s['url'], response, representation(db, s['id']))
            print(s['id'], 'new', new, file=sys.stderr)
        except (subprocess.CalledProcessError, ET.ParseError, http.FetchFailure) as ex:
            if batch:
                batch.resource_error('feed', s['url'], ex)
                print(s['id'], 'feed error', ex.code if isinstance(ex, http.FetchFailure) else 'invalid_content', file=sys.stderr)
            else:
                print(s['id'], 'feed error', str(ex)[:200], file=sys.stderr)


def entries(db):
    """Every stored entry, newest first, with image paths that exist."""
    if not db.execute("select 1 from sqlite_master where type='table' and name='entry'").fetchone():
        return []
    return [dict(source=source, id=i, ts=ts, title=title, body=body, url=url,
                 images=[p for p in json.loads(images) if os.path.isfile(os.path.join(telegram.D, p))])
            for source, i, ts, title, body, url, images in db.execute('select * from entry order by ts desc')]

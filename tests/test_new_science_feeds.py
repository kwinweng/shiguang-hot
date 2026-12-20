"""Configured feeds through collect and the Chinese publication gate. Synthetic I/O only."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from rebang.chinese_news import site_item
from rebang.ingest import core

NEW = ('mit-news-ai', 'ieee-spectrum', 'nasa-earth')
NOW = datetime.fromisoformat('2026-12-12T10:00:00+08:00')
PAGE = ('<article><p>' + 'The research team measured the local climate. ' * 24 +
        '</p><figure><img src="https://example.org/p.png"><figcaption>Study site.</figcaption></figure>'
        '<p>' + 'Scientists published their analysis. ' * 18 + '</p></article>')


def translate(texts, lang, kinds=None):
    def render(text):
        if text.startswith('New results'):
            return '科研团队发布实验结果'
        if text.startswith('Researchers'):
            return '一项新研究的主要发现。'
        if text.startswith('The research'):
            return '研究团队分析了观测点的气候变化。'
        if text.startswith('Study site'):
            return '研究站点示意图。'
        return '科学家仔细分析并发表了研究结果。'
    return ['\n\n'.join(render(p) for p in t.split('\n\n')) for t in texts]


def collect(cache, ids=NEW, length=800, mode='full', count=1):
    table = core.source_table()
    feeds = {table[sid][1]['url']: sid for sid in ids}
    calls = []
    plain = ('Researchers published the latest findings of this scientific study. ' * 100)[:length-1] + 'X'

    def http(url, now):
        if url.startswith('https://example.org/article/'):
            calls.append(url)
            if mode == 'failure':
                raise TimeoutError()
            if mode == 'paid':
                return PAGE.replace('</article>', '<div class="paywall">Subscribe to continue reading.</div></article>')
            return '<article>Only a summary.</article>' if mode == 'short' else PAGE
        sid = feeds.get(url)
        if mode == 'shared' and sid:
            sid = 'shared'
        rows = ''.join(f'<item><title>New results from field experiments</title>'
                       f'<link>https://example.org/article/{sid}/{i}</link>'
                       f'<pubDate>Fri, 11 Dec 2026 08:00:00 GMT</pubDate>'
                       f'<description><![CDATA[<p>{plain}</p>]]></description></item>'
                       for i in range(count) if sid)
        return f'<rss><channel>{rows}</channel></rss>'.encode()

    with patch.object(core, 'telegram_items', return_value=([], [])), patch.object(core, 'telegram_sources', return_value=[]):
        result = core.collect(NOW, fetch=True, cache=cache, db=cache / 'unused',
                              http_get=http, inbox_loader=lambda _: [],
                              translator=None if mode == 'missing' else (translate, 'fixture'))
    return result['items'], calls


class ScienceFeeds(unittest.TestCase):
    def test_threshold_and_layout(self):
        for n in (799, 800, 801, 4000):
            with self.subTest(n=n), tempfile.TemporaryDirectory() as tmp:
                items, calls = collect(Path(tmp), length=n)
                self.assertEqual({x['source_id'] for x in items}, set(NEW))
                self.assertEqual(len(calls), 3)
                self.assertEqual(set(calls), {x['url'] for x in items})
                for item in items:
                    self.assertEqual(item['channel'], 'tech-ai')
                    self.assertEqual(item['web_body_source'], 'article')
                    public = site_item(item)
                    self.assertEqual([b['type'] for b in public['blocks']], ['p', 'img', 'p', 'p'])
                    self.assertEqual(public['blocks'][2]['text'], '研究站点示意图。')
                    item['translation']['summary_source'] = 'stale'
                    self.assertIsNone(site_item(item))

    def test_cached_success_and_failures(self):
        for mode in ('full', 'short', 'paid', 'failure', 'missing'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                for expected in (3, 0):
                    items, calls = collect(Path(tmp), mode=mode)
                    # Transient TimeoutError retries once per URL on initial fetch, then stays cached (0 calls).
                    expected_calls = expected * 2 if mode == 'failure' else expected
                    self.assertEqual(len(calls), expected_calls)
                    self.assertEqual(len(set(calls)), expected)
                    self.assertEqual(len(items), 3)
                    for item in items:
                        self.assertEqual(bool(site_item(item)), mode == 'full')
                        if mode == 'paid':
                            self.assertEqual(item['web_body_source'], 'paid_preview')

    def test_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            items, calls = collect(Path(tmp), count=15)
            self.assertEqual(len(items), 45)
            self.assertEqual(len(calls), 40)
            self.assertEqual(len(set(calls)), 40)
            self.assertEqual(sum(site_item(i) is not None for i in items), 40)
            self.assertTrue(all(site_item(i) is None for i in items if i['url'] not in calls))

    def test_existing_feeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            items, calls = collect(Path(tmp), ('google-blog', 'of-dollars-and-data'))
            # Both web news sources lack RSS blocks, so should_extract() extracts both even at >= HAVE_BODY_CHARS.
            self.assertEqual(set(calls), {
                'https://example.org/article/of-dollars-and-data/0',
                'https://example.org/article/google-blog/0',
            })
            self.assertEqual({i['source_id'] for i in items if site_item(i)}, {'of-dollars-and-data', 'google-blog'})

    def test_shared_url_and_unchecked_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items, calls = collect(root, mode='shared')
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(items), 3)
            self.assertTrue(all(site_item(x) for x in items))
            path = root / 'extract' / 'pages.json'
            data = json.loads(path.read_text())
            for hit in data['entries'].values():
                hit.pop('paid_checked')
            path.write_text(json.dumps(data))
            items, calls = collect(root, mode='shared')
            self.assertEqual(len(calls), 1)
            self.assertTrue(all(site_item(x) for x in items))

    def test_disabled_and_near_match(self):
        table = core.source_table()
        slug, cfg = table['ieee-spectrum']
        table['ieee-spectrum'] = (slug, dict(cfg, enabled=False))
        other = 'ieee-spectrum-other'
        table[other] = (slug, dict(cfg, id=other, url='https://example.org/other.rss'))
        with patch.object(core, 'source_table', return_value=table), tempfile.TemporaryDirectory() as tmp:
            items, calls = collect(Path(tmp), NEW + (other,))
            self.assertEqual({i['source_id'] for i in items}, {'mit-news-ai', 'nasa-earth', other})
            self.assertEqual(len(calls), 2)
            self.assertFalse(any('ieee-spectrum' in url for url in calls))

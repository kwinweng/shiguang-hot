"""Comprehensive offline unit + red-team regression suite for PR 841-A (adapters base).

100% offline (zero external network access, zero real tg.db, zero secrets).
Covers:
1. Gzip & plain RSS transport via real local HTTP server (`shiguang/ingest/http.py --compressed`).
2. SSRF / IP literals / private-loopback-reserved / HTTP downgrade / redirect escape / host allowlist.
3. Oversized payload rejection (`--max-filesize` curl exit 63 + post-download byte cap).
4. B1 regression guard (`content:encoded` default vs opt-in vs empty-description fallback).
5. B3 missing `<pubDate>` RSS + consecutive rounds (article `<meta>` / JSON-LD / persistent `first_seen`).
6. B3 sitemap (`lastmod` never pollutes `published_at`, depth-1 limit, XXE defense, baseline suppression) & `html_list`.
7. Cookbook `registry.yaml` stdlib parser (sanitized real OpenAI/Claude fixtures + 400-entry empty-cache anti-backfill).
8. 120s total new-adapter time budget degradation + B4 `require_full` equivalence + B4 self-bodied contract + B9 schema lock.
"""
from __future__ import annotations

import copy
import gzip
import json
import os
import subprocess
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from rebang.bloggers.common import blocks_text
from rebang.contract import load_channels, require_full_source_ids, schema, source_adapter, validate_items_envelope
from rebang.extract import HAVE_BODY_CHARS, should_extract
from rebang.ingest import core
from rebang.ingest.adapters import (
    BudgetExhausted,
    FirstSeenStore,
    apply_discovery_baseline,
    apply_self_bodied_blocks,
    collect_cookbook_registry,
    collect_html_list,
    collect_sitemap,
    extract_article_published_at,
    is_self_bodied_item,
    parse_html_list,
    parse_registry_yaml,
    parse_sitemap,
    parse_timestamp,
    render_cookbook_url,
    select_cookbook_entries,
)
from shiguang.ingest import http, web

BEIJING = ZoneInfo('Asia/Shanghai')
NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=BEIJING)
FIX_DIR = Path(__file__).resolve().parent / 'fixtures' / 'rebang' / 'adapters'


def _article_html(title: str, body_sentence: str, *, meta_pub: str | None = None,
                  json_ld_pub: str | None = None, json_ld_mod: str | None = None) -> bytes:
    head_bits = [f'<title>{title}</title>']
    if meta_pub:
        head_bits.append(f'<meta property="article:published_time" content="{meta_pub}">')
    if json_ld_pub or json_ld_mod:
        ld = {'@context': 'https://schema.org', '@type': 'Article', 'headline': title}
        if json_ld_pub:
            ld['datePublished'] = json_ld_pub
        if json_ld_mod:
            ld['dateModified'] = json_ld_mod
        head_bits.append(f'<script type="application/ld+json">{json.dumps(ld)}</script>')
    paragraphs = ''.join(f'<p>{body_sentence} Section {i} explains architectural tradeoffs in detail.</p>' for i in range(12))
    return (
        f'<!doctype html><html><head>{"".join(head_bits)}</head>'
        f'<body><article><h1>{title}</h1>{paragraphs}</article></body></html>'
    ).encode('utf-8')


# ---------------------------------------------------------------------------
# Red-team 1: Gzip-compressed RSS + plain RSS via real local curl transport
# ---------------------------------------------------------------------------

def test_http_request_enables_compressed_for_gzip_and_plain_rss():
    rss_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<rss version="2.0"><channel><title>DeepMind Synthetic</title>'
        b'<item><title>Gzip Feed Entry</title><link>https://deepmind.example.test/p/1</link>'
        b'<guid>dm-1</guid><pubDate>Fri, 18 Dec 2026 08:00:00 +0000</pubDate>'
        b'<description>Compressed payload decoded cleanly by curl --compressed.</description></item>'
        b'</channel></rss>'
    )
    gzipped = gzip.compress(rss_xml)
    seen_accept: list[str | None] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen_accept.append(self.headers.get('Accept-Encoding'))
            if self.path == '/gzip.xml':
                self.send_response(200)
                self.send_header('Content-Type', 'application/rss+xml')
                self.send_header('Content-Encoding', 'gzip')
                self.send_header('Content-Length', str(len(gzipped)))
                self.end_headers()
                self.wfile.write(gzipped)
            else:
                self.send_response(200)
                self.send_header('Content-Type', 'application/rss+xml')
                self.send_header('Content-Length', str(len(rss_xml)))
                self.end_headers()
                self.wfile.write(rss_xml)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        origin = f'http://127.0.0.1:{server.server_port}'
        gz_resp = http.request(origin + '/gzip.xml')
        plain_resp = http.request(origin + '/plain.xml')
    finally:
        server.shutdown()
        server.server_close()

    assert gz_resp.status == 200
    assert plain_resp.status == 200
    assert gz_resp.body == rss_xml
    assert plain_resp.body == rss_xml
    assert any(h and 'gzip' in h.lower() for h in seen_accept)
    parsed = web.parse(gz_resp.body)
    assert len(parsed) == 1
    assert parsed[0]['title'] == 'Gzip Feed Entry'


# ---------------------------------------------------------------------------
# Red-team 2 & 3: SSRF / private IP / host allowlist / redirect escape / max-filesize
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('bad_url', [
    'http://allowed.example.test/post',
    'file:///etc/passwd',
    'ftp://allowed.example.test/feed.xml',
    'https://127.0.0.1/admin',
    'https://[::1]/admin',
    'https://10.0.0.1/internal',
    'https://172.16.0.1/internal',
    'https://192.168.1.1/router',
    'https://169.254.169.254/latest/meta-data/',
    'https://[::ffff:127.0.0.1]/',
    'https://8.8.8.8/dns',
    'https://2130706433/int-ip',
    'https://0x7f000001/hex-ip',
    'https://127.1/short-ip',
    'https://0177.0.0.1/octal-ip',
    'https://localhost/secret',
    'https://sub.localhost/secret',
    'https://nas.local/secret',
    'https://svc.internal/secret',
    'https://hidden.onion/secret',
    'https://metadata/computeMetadata',
    'https://allowed.example.test@evil.example.test/post',
    'https://allowed.example.test:0/post',
    'https://allowed.example.test/a b',
    'https://allowed.example.test\\evil.test/x',
])
def test_restricted_url_validator_blocks_ssrf_and_unsafe_urls(bad_url):
    with pytest.raises(http.FetchFailure) as caught:
        http.validate_public_https_url(bad_url, allowed_hosts=['allowed.example.test'])
    assert caught.value.code == 'unsafe_url'


@pytest.mark.parametrize('cross_host_url', [
    'https://evil.example.test/post',
    'https://sub.allowed.example.test/post',
    'https://notallowed.example.test/post',
])
def test_restricted_url_validator_blocks_out_of_whitelist_hosts(cross_host_url):
    with pytest.raises(http.FetchFailure) as caught:
        http.validate_public_https_url(cross_host_url, allowed_hosts=['allowed.example.test'])
    assert caught.value.code == 'host_not_allowed'


def test_restricted_url_validator_allows_www_apex_and_checks_public_ips():
    assert http.validate_public_https_url('https://www.allowed.example.test/blog/1', allowed_hosts=['allowed.example.test'])
    assert http.validate_public_https_url('https://allowed.example.test/blog/1', allowed_hosts=['www.allowed.example.test'])
    assert http.is_public_ip('93.184.216.34') is True
    for non_public in ('127.0.0.1', '10.1.2.3', '172.16.0.5', '192.168.0.1', '169.254.169.254',
                       '0.0.0.0', '224.0.0.1', '::1', 'fc00::1', 'fe80::1', '::ffff:127.0.0.1'):
        assert http.is_public_ip(non_public) is False


def test_request_restricted_flags_redirect_validation_and_size_caps(monkeypatch):
    calls: list[list[str]] = []

    def fake_run_ok(cmd, **kwargs):
        calls.append(cmd)
        fd = int(cmd[cmd.index('-D') + 1].rsplit('/', 1)[1])
        if cmd[-1].endswith('/start'):
            os.write(fd, b'HTTP/2 302\r\nLocation: /final\r\n\r\n')
            return subprocess.CompletedProcess(cmd, 0, b'', b'')
        os.write(fd, b'HTTP/2 200\r\nContent-Type: text/html\r\n\r\n')
        return subprocess.CompletedProcess(cmd, 0, b'<html>ok</html>', b'')

    monkeypatch.setattr(http.subprocess, 'run', fake_run_ok)
    resp = http.request_restricted(
        'https://allowed.example.test/start',
        allowed_hosts=['allowed.example.test'],
        max_bytes=http.DEFAULT_MAX_PAGE_BYTES,
    )
    assert resp.status == 200
    assert resp.body == b'<html>ok</html>'
    assert len(calls) == 2
    cmd0 = calls[0]
    assert '--compressed' in cmd0
    assert cmd0[cmd0.index('--proto') + 1] == '=https'
    assert cmd0[cmd0.index('--proto-redir') + 1] == '=https'
    assert cmd0[cmd0.index('--max-redirs') + 1] == '5'
    assert cmd0[cmd0.index('--max-filesize') + 1] == str(http.DEFAULT_MAX_PAGE_BYTES)

    # Redirect escape to external host or private IP must be blocked BEFORE second curl call.
    for evil_location, expected_code in (
        (b'https://evil.example.test/steal', 'host_not_allowed'),
        (b'https://169.254.169.254/latest/meta-data/', 'unsafe_url'),
        (b'http://allowed.example.test/downgrade', 'unsafe_url'),
    ):
        escape_calls = []

        def fake_redirect(cmd, **kwargs):
            escape_calls.append(cmd)
            fd = int(cmd[cmd.index('-D') + 1].rsplit('/', 1)[1])
            os.write(fd, b'HTTP/2 302\r\nLocation: ' + evil_location + b'\r\n\r\n')
            return subprocess.CompletedProcess(cmd, 0, b'', b'')

        monkeypatch.setattr(http.subprocess, 'run', fake_redirect)
        with pytest.raises(http.FetchFailure) as caught:
            http.request_restricted('https://allowed.example.test/go', allowed_hosts=['allowed.example.test'])
        assert caught.value.code == expected_code
        assert len(escape_calls) == 1

    # > 5 redirects must fail cleanly.
    def fake_loop(cmd, **kwargs):
        fd = int(cmd[cmd.index('-D') + 1].rsplit('/', 1)[1])
        os.write(fd, b'HTTP/2 302\r\nLocation: /loop\r\n\r\n')
        return subprocess.CompletedProcess(cmd, 0, b'', b'')

    monkeypatch.setattr(http.subprocess, 'run', fake_loop)
    with pytest.raises(http.FetchFailure) as caught:
        http.request_restricted('https://allowed.example.test/loop', allowed_hosts=['allowed.example.test'])
    assert caught.value.code == 'too_many_redirects'

    # Oversized via curl exit code 63 (CURLE_FILESIZE_EXCEEDED).
    monkeypatch.setattr(http.subprocess, 'run', lambda cmd, **kw: subprocess.CompletedProcess(cmd, 63, b'', b''))
    with pytest.raises(http.FetchFailure) as caught:
        http.request_restricted('https://allowed.example.test/big', max_bytes=1024)
    assert caught.value.code == 'response_too_large'

    # Oversized chunked/zip-bomb body after decompression.
    def fake_chunked_oversize(cmd, **kwargs):
        fd = int(cmd[cmd.index('-D') + 1].rsplit('/', 1)[1])
        os.write(fd, b'HTTP/2 200\r\n\r\n')
        return subprocess.CompletedProcess(cmd, 0, b'x' * 2049, b'')

    monkeypatch.setattr(http.subprocess, 'run', fake_chunked_oversize)
    with pytest.raises(http.FetchFailure) as caught:
        http.request_restricted('https://allowed.example.test/bomb', max_bytes=2048)
    assert caught.value.code == 'response_too_large'


# ---------------------------------------------------------------------------
# Red-team 4: B1 strict regression guard for RSS content:encoded
# ---------------------------------------------------------------------------

def test_b1_content_encoded_is_opt_in_and_preserves_extraction_for_default_feeds():
    long_html = '<p>' + ('Detailed WordPress full post paragraph with technical analysis. ' * 25) + '</p>'
    assert len(long_html) > HAVE_BODY_CHARS
    rss = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
        '<channel><title>WP Blog</title>'
        '<item><title>Short Excerpt Plus Encoded</title>'
        '<link>https://blog.example.test/post-1</link><guid>wp-1</guid>'
        '<pubDate>Fri, 18 Dec 2026 09:00:00 +0000</pubDate>'
        '<description><![CDATA[<p>Short RSS excerpt under 200 chars.</p>]]></description>'
        f'<content:encoded><![CDATA[{long_html}]]></content:encoded></item>'
        '<item><title>Empty Description Fallback</title>'
        '<link>https://blog.example.test/post-2</link><guid>wp-2</guid>'
        '<pubDate>Fri, 18 Dec 2026 08:00:00 +0000</pubDate>'
        '<description></description>'
        '<content:encoded><![CDATA[<p>Fallback text when description is empty.</p>]]></content:encoded></item>'
        '</channel></rss>'
    ).encode('utf-8')

    default_entries = {e['id']: e for e in web.parse(rss)}
    assert default_entries['wp-1']['body'] == 'Short RSS excerpt under 200 chars.'
    assert len(default_entries['wp-1']['body']) < HAVE_BODY_CHARS
    # Existing English feeds MUST still be eligible for full-page article extraction!
    assert should_extract({'url': 'https://blog.example.test/post-1', 'body': default_entries['wp-1']['body']}) is True
    # Empty description falls back to content:encoded.
    assert default_entries['wp-2']['body'] == 'Fallback text when description is empty.'

    opt_in_entries = {e['id']: e for e in web.parse(rss, use_content_encoded=True)}
    assert len(opt_in_entries['wp-1']['body']) > HAVE_BODY_CHARS
    assert 'Detailed WordPress full post paragraph' in opt_in_entries['wp-1']['body']


# ---------------------------------------------------------------------------
# Red-team 5: B3 undated RSS + two consecutive runs (meta / JSON-LD / first_seen)
# ---------------------------------------------------------------------------

def test_b3_undated_rss_fallback_date_preserves_meta_and_stable_first_seen_across_runs(tmp_path, monkeypatch):
    undated_rss = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<rss version="2.0"><channel><title>No PubDate Lab</title>'
        b'<item><title>Post With Meta Date</title><link>https://lab.example.test/post-meta</link>'
        b'<guid>p-meta</guid><description>Short summary for meta post.</description></item>'
        b'<item><title>Post With JsonLd Date</title><link>https://lab.example.test/post-jsonld</link>'
        b'<guid>p-jsonld</guid><description>Short summary for jsonld post.</description></item>'
        b'<item><title>Post Without Any Date</title><link>https://lab.example.test/post-nodate</link>'
        b'<guid>p-nodate</guid><description>Short summary for nodate post.</description></item>'
        b'</channel></rss>'
    )
    # Without fallback_date, existing behavior drops undated entries.
    assert web.parse(undated_rss) == []
    # With fallback_date, entries are retained with ts=None and needs_date_fallback=True.
    kept = web.parse(undated_rss, with_publication=True, fallback_date='article_meta_or_first_seen')
    assert len(kept) == 3
    assert all(e['ts'] is None and e['needs_date_fallback'] is True for e in kept)

    fake_channels = {
        'schema': 'rebang.channels/1',
        'channels': [{
            'slug': 'tools', 'name': '工具与项目', 'order': 1,
            'sources': [{
                'id': 'lab-rss', 'name': 'Lab RSS', 'type': 'feed',
                'url': 'https://lab.example.test/rss.xml',
                'article_hosts': ['lab.example.test'],
                'adapter': 'rss_atom',
                'adapter_config': {'fallback_date': 'article_meta_or_first_seen', 'initial_backfill_limit': 5},
            }],
        }],
        'excluded_sources': [],
        'highlights': {'source_id': 'hot-daily', 'name': '今日重点'},
    }
    monkeypatch.setattr(core, 'load_channels', lambda: fake_channels)
    monkeypatch.setattr(core, 'telegram_sources', lambda: [])

    pages = {
        'https://lab.example.test/rss.xml': undated_rss,
        'https://lab.example.test/post-meta': _article_html(
            'Post With Meta Date',
            'This synthetic research post documents benchmark latency reductions.',
            meta_pub='2026-12-16T04:30:00Z',
        ),
        'https://lab.example.test/post-jsonld': _article_html(
            'Post With JsonLd Date',
            'This synthetic engineering note explains memory layout optimizations.',
            json_ld_pub='2026-12-15T10:00:00+00:00',
            json_ld_mod='2026-12-19T09:00:00+00:00',  # dateModified MUST be ignored!
        ),
        'https://lab.example.test/post-nodate': _article_html(
            'Post Without Any Date',
            'This synthetic post has neither meta tags nor JSON-LD timestamps.',
        ),
    }

    t1 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=BEIJING)
    t2 = t1 + timedelta(hours=3)
    cache_dir = tmp_path / 'cache'
    missing_db = tmp_path / 'no-tg.db'

    env1 = core.collect(t1, fetch=True, db=missing_db, cache=cache_dir, http_get=lambda u, _: pages[u],
                        inbox_loader=lambda _: [], translator=None)
    by_id_1 = {i['id']: i for i in env1['items']}
    assert by_id_1['lab-rss:p-meta']['published_at'] == '2026-12-16T12:30:00+08:00'
    assert by_id_1['lab-rss:p-meta']['published_at_verified'] is True
    assert by_id_1['lab-rss:p-jsonld']['published_at'] == '2026-12-15T18:00:00+08:00'
    assert by_id_1['lab-rss:p-nodate']['published_at'] == '2026-12-19T10:00:00+08:00'
    assert by_id_1['lab-rss:p-nodate']['published_at_verified'] is False
    # Internal fallback keys must be stripped from output envelope.
    for item in env1['items']:
        assert '_needs_date_fallback' not in item
        assert '_needs_title_fallback' not in item

    # Round 2 three hours later (online fetch): timestamps MUST NOT drift to T2!
    env2 = core.collect(t2, fetch=True, db=missing_db, cache=cache_dir, http_get=lambda u, _: pages[u],
                        inbox_loader=lambda _: [], translator=None)
    by_id_2 = {i['id']: i for i in env2['items']}
    assert by_id_2['lab-rss:p-meta']['published_at'] == by_id_1['lab-rss:p-meta']['published_at']
    assert by_id_2['lab-rss:p-jsonld']['published_at'] == by_id_1['lab-rss:p-jsonld']['published_at']
    assert by_id_2['lab-rss:p-nodate']['published_at'] == '2026-12-19T10:00:00+08:00'

    # Round 3 offline (--no-fetch): timestamps STILL identical!
    env3 = core.collect(t2 + timedelta(hours=2), fetch=False, db=missing_db, cache=cache_dir,
                        http_get=lambda u, _: (_ for _ in ()).throw(AssertionError('offline')),
                        inbox_loader=lambda _: [], translator=None)
    by_id_3 = {i['id']: i for i in env3['items']}
    assert by_id_3['lab-rss:p-meta']['published_at'] == by_id_1['lab-rss:p-meta']['published_at']
    assert by_id_3['lab-rss:p-nodate']['published_at'] == '2026-12-19T10:00:00+08:00'


# ---------------------------------------------------------------------------
# Red-team 6: Sitemap (lastmod isolation, XXE, depth-1, host filter, baseline) & html_list
# ---------------------------------------------------------------------------

def test_sitemap_xxe_rejected_and_lastmod_never_pollutes_published_at(tmp_path):
    xxe = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "boom">]><urlset><url><loc>https://lab.example.test/news/1</loc></url></urlset>'
    with pytest.raises(ValueError, match='unsafe_xml'):
        parse_sitemap(xxe, allowed_hosts=['lab.example.test'])

    # Sitemap index with: (a) valid child urlset, (b) depth-2 nested sitemapindex (must be ignored),
    # (c) cross-host child sitemap (must be blocked).
    sitemap_index = b'''<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://lab.example.test/sitemap-news.xml</loc><lastmod>2026-12-19</lastmod></sitemap>
      <sitemap><loc>https://lab.example.test/sitemap-nested.xml</loc><lastmod>2026-12-18</lastmod></sitemap>
      <sitemap><loc>https://evil.example.test/sitemap-evil.xml</loc><lastmod>2026-12-19</lastmod></sitemap>
      <sitemap><loc>https://127.0.0.1/sitemap-local.xml</loc><lastmod>2026-12-19</lastmod></sitemap>
    </sitemapindex>'''

    nested_index = b'''<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://lab.example.test/sitemap-depth2.xml</loc></sitemap>
    </sitemapindex>'''

    def make_urlset(bump_old_15: bool = False) -> bytes:
        nodes = []
        for idx in range(1, 21):
            lm = '2026-12-19T18:00:00Z' if (bump_old_15 and idx == 15) else f'2026-12-{20 - idx:02d}T12:00:00Z' if idx < 20 else '2026-11-28T12:00:00Z'
            nodes.append(f'<url><loc>https://lab.example.test/news/post-{idx}</loc><lastmod>{lm}</lastmod></url>')
        # Adversarial URLs that MUST be filtered out:
        nodes.append('<url><loc>https://evil.example.test/news/ssrf</loc><lastmod>2026-12-19T23:00:00Z</lastmod></url>')
        nodes.append('<url><loc>http://lab.example.test/news/insecure</loc><lastmod>2026-12-19T23:00:00Z</lastmod></url>')
        nodes.append('<url><loc>https://127.0.0.1/news/loopback</loc><lastmod>2026-12-19T23:00:00Z</lastmod></url>')
        nodes.append('<url><loc>https://lab.example.test/news/careers-excluded</loc><lastmod>2026-12-19T23:00:00Z</lastmod></url>')
        return ('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                + ''.join(nodes) + '</urlset>').encode('utf-8')

    depth2_fetched = []
    source = {
        'id': 'lab-sitemap', 'name': 'Lab Sitemap', 'type': 'feed',
        'url': 'https://lab.example.test/sitemap.xml',
        'article_hosts': ['lab.example.test'],
        'adapter': 'sitemap',
        'adapter_config': {
            'url_pattern': r'/news/',
            'exclude_pattern': r'careers-excluded',
            'initial_backfill_limit': 5,
            'max_items_per_run': 5,
        },
    }

    store = FirstSeenStore(tmp_path / 'first_seen.json')
    t1 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=BEIJING)
    t2 = t1 + timedelta(hours=4)

    def fetch_round1(url, *, allowed_hosts=None, max_bytes=None):
        http.validate_public_https_url(url, allowed_hosts=allowed_hosts)
        if url.endswith('/sitemap.xml'):
            return sitemap_index
        if url.endswith('/sitemap-news.xml'):
            return make_urlset(bump_old_15=False)
        if url.endswith('/sitemap-nested.xml'):
            return nested_index
        if url.endswith('/sitemap-depth2.xml'):
            depth2_fetched.append(url)
            return b'<urlset/>'
        raise AssertionError(f'unexpected fetch: {url}')

    r1 = collect_sitemap(source, fetch_fn=fetch_round1, now=t1, first_seen_store=store)
    store.save()
    assert depth2_fetched == []
    assert [e['url'] for e in r1] == [f'https://lab.example.test/news/post-{i}' for i in range(1, 6)]
    # lastmod MUST NEVER become ts/published_at!
    assert all(e['ts'] is None and e['needs_date_fallback'] is True for e in r1)
    assert all(e['first_seen'] == '2026-12-19T10:00:00+08:00' for e in r1)

    # Round 2: old post-15 gets its lastmod bumped to newest -> MUST stay suppressed (baseline_only)!
    store_reloaded = FirstSeenStore(tmp_path / 'first_seen.json')

    def fetch_round2(url, *, allowed_hosts=None, max_bytes=None):
        http.validate_public_https_url(url, allowed_hosts=allowed_hosts)
        if url.endswith('/sitemap.xml'):
            return sitemap_index
        if url.endswith('/sitemap-news.xml'):
            return make_urlset(bump_old_15=True)
        if url.endswith('/sitemap-nested.xml'):
            return nested_index
        raise AssertionError(f'unexpected fetch: {url}')

    r2 = collect_sitemap(source, fetch_fn=fetch_round2, now=t2, first_seen_store=store_reloaded)
    assert 'https://lab.example.test/news/post-15' not in [e['url'] for e in r2]
    assert [e['url'] for e in r2] == [f'https://lab.example.test/news/post-{i}' for i in range(1, 6)]
    assert all(e['first_seen'] == '2026-12-19T10:00:00+08:00' for e in r2)


def test_html_list_adapter_extracts_joins_dedupes_and_enforces_host_whitelist(tmp_path):
    html = '''<!doctype html><html><body>
      <main>
        <a class="post-card" href="/blog/launch-1"><h2>Launch One</h2></a>
        <a class="post-card" href="/blog/launch-1/?utm_source=rss#top"><h2>Launch One Dup</h2></a>
        <a class="post-card" href="https://lab.example.test/blog/launch-2">Launch Two</a>
        <a class="post-card" href="https://evil.example.test/blog/phish">Cross Host</a>
        <a class="post-card" href="http://lab.example.test/blog/http-only">Insecure</a>
        <a class="post-card" href="https://127.0.0.1/blog/ssrf">Loopback</a>
        <a class="post-card" href="javascript:alert(1)">XSS</a>
        <a class="post-card" href="/blog/careers-skip">Excluded</a>
        <a class="post-card" href="/blog/launch-3">Launch Three</a>
      </main>
    </body></html>'''
    parsed = parse_html_list(
        html,
        base_url='https://lab.example.test/blog/',
        allowed_hosts=['lab.example.test'],
        link_selector='a.post-card',
        url_pattern=r'/blog/',
        exclude_pattern=r'careers-skip',
        max_items=2,
    )
    assert [(e['title'], e['url']) for e in parsed] == [
        ('Launch One', 'https://lab.example.test/blog/launch-1'),
        ('Launch Two', 'https://lab.example.test/blog/launch-2'),
    ]
    assert all(e['ts'] is None and e['needs_date_fallback'] is True for e in parsed)

    source = {
        'id': 'lab-html', 'name': 'Lab HTML', 'type': 'feed',
        'url': 'https://lab.example.test/blog/',
        'article_hosts': ['lab.example.test'],
        'adapter': 'html_list',
        'adapter_config': {
            'link_selector': 'a.post-card',
            'url_pattern': r'/blog/',
            'exclude_pattern': r'careers-skip',
            'initial_backfill_limit': 2,
            'max_items_per_run': 5,
        },
    }
    store = FirstSeenStore(tmp_path / 'first_seen.json')
    out = collect_html_list(source, fetch_fn=lambda u, **kw: html.encode('utf-8'), now=NOW, first_seen_store=store)
    assert len(out) == 2
    assert store.get_entry('lab-html', 'https://lab.example.test/blog/launch-3')['baseline_only'] is True


# ---------------------------------------------------------------------------
# Red-team 7: Cookbook registry.yaml stdlib parser + 400-entry empty-cache anti-backfill
# ---------------------------------------------------------------------------

def test_cookbook_sanitized_real_fixtures_parse_and_map_to_verified_ssr_urls():
    openai_entries = parse_registry_yaml((FIX_DIR / 'openai_cookbook_registry_sample.yaml').read_bytes())
    assert len(openai_entries) == 4
    assert openai_entries[2]['title'] == 'Function calling for nearby places: Leveraging external APIs and customer profiles'
    assert openai_entries[2]['path'] == 'examples/Function_calling_finding_nearby_places.ipynb'
    assert openai_entries[3]['archived'] is True

    openai_source = {
        'id': 'openai-cookbook', 'name': 'OpenAI Cookbook', 'type': 'feed',
        'url': 'https://raw.githubusercontent.com/openai/openai-cookbook/main/registry.yaml',
        'article_hosts': ['developers.openai.com'],
        'adapter': 'cookbook_registry',
        'adapter_config': {
            'since': '2026-11-01',
            'initial_backfill_limit': 2,
            'render_url_template': 'https://developers.openai.com/cookbook/{path_no_ext}',
        },
    }
    openai_out = collect_cookbook_registry(
        openai_source,
        fetch_fn=lambda u, **kw: (FIX_DIR / 'openai_cookbook_registry_sample.yaml').read_bytes(),
        now=NOW,
    )
    assert [e['url'] for e in openai_out] == [
        'https://developers.openai.com/cookbook/examples/audio/diarization/audio_understanding_diarization',
        'https://developers.openai.com/cookbook/articles/sop_to_voice_agent_builder',
    ]

    claude_entries = parse_registry_yaml((FIX_DIR / 'claude_cookbooks_registry_sample.yaml').read_bytes())
    assert len(claude_entries) == 3
    assert claude_entries[1]['title'] == 'Managed Agents tutorial: iterate on a failing test suite'
    assert 'streaming loops' in claude_entries[1]['description']

    claude_source = {
        'id': 'claude-cookbooks', 'name': 'Claude Cookbooks', 'type': 'feed',
        'url': 'https://raw.githubusercontent.com/anthropics/claude-cookbooks/main/registry.yaml',
        'article_hosts': ['platform.claude.com'],
        'adapter': 'cookbook_registry',
        'adapter_config': {
            'since': '2026-12-01',
            'initial_backfill_limit': 3,
            'render_url_template': 'https://platform.claude.com/cookbook/{path_slug}',
        },
    }
    claude_out = collect_cookbook_registry(
        claude_source,
        fetch_fn=lambda u, **kw: (FIX_DIR / 'claude_cookbooks_registry_sample.yaml').read_bytes(),
        now=NOW,
    )
    assert [e['url'] for e in claude_out] == [
        'https://platform.claude.com/cookbook/managed-agents-data-analyst-agent',
        'https://platform.claude.com/cookbook/managed-agents-cma-iterate-fix-failing-tests',
        'https://platform.claude.com/cookbook/capabilities-content-moderation-guide',
    ]


def test_cookbook_400_entries_empty_cache_never_backfills_history_and_blocks_traversal():
    base_day = datetime(2025, 1, 1, tzinfo=BEIJING)
    yaml_chunks = ['# Synthetic 400-entry cookbook registry']
    # 395 historical entries from 2025-01-01..2026-01-30
    for i in range(395):
        d = (base_day + timedelta(days=i)).strftime('%Y-%m-%d')
        yaml_chunks.append(
            f"- title: Historical Notebook {i}\n"
            f"  path: examples/hist_{i:03d}.ipynb\n"
            f"  description: Old notebook {i}.\n"
            f"  date: '{d}'\n"
        )
    # 2 archived entries after since (MUST be skipped)
    yaml_chunks.append(
        "- title: Archived Recent\n  path: examples/archived_recent.ipynb\n"
        "  date: '2026-12-18'\n  archived: true\n"
    )
    # 3 active entries >= since (2026-12-15)
    for i, d in enumerate(('2026-12-16', '2026-12-17', '2026-12-19'), start=1):
        yaml_chunks.append(
            f"- title: New Release {i}\n"
            f"  path: examples/new_{i}.ipynb\n"
            f"  description: Fresh notebook {i}.\n"
            f"  date: '{d}'\n"
        )
    # 1 path traversal entry (MUST be rejected)
    yaml_chunks.append(
        "- title: Evil Traversal\n  path: ../../etc/passwd\n  date: '2026-12-19'\n"
    )
    raw_yaml = '\n'.join(yaml_chunks).encode('utf-8')

    parsed = parse_registry_yaml(raw_yaml)
    assert len(parsed) == 400
    selected = select_cookbook_entries(parsed, since='2026-12-15', initial_backfill_limit=5)
    # 3 entries >= since + 2 newest historical entries = exactly 5 entries total!
    assert len(selected) == 5
    assert [e['path'] for e in selected[:3]] == ['examples/new_3.ipynb', 'examples/new_2.ipynb', 'examples/new_1.ipynb']
    assert all(e['path'] != 'examples/archived_recent.ipynb' for e in selected)
    assert render_cookbook_url({'path': '../../etc/passwd'}, 'https://developers.openai.com/cookbook/{path_no_ext}',
                               allowed_hosts=['developers.openai.com']) is None
    assert render_cookbook_url({'path': 'examples/ok.ipynb'}, 'https://evil.example.test/{path_no_ext}',
                               allowed_hosts=['developers.openai.com']) is None

    # GitHub API host must be blocked.
    api_source = {
        'id': 'bad-api-cb', 'name': 'Bad API', 'type': 'feed',
        'url': 'https://api.github.com/repos/openai/openai-cookbook/contents/registry.yaml',
        'article_hosts': ['developers.openai.com'],
        'adapter': 'cookbook_registry',
        'adapter_config': {'render_url_template': 'https://developers.openai.com/cookbook/{path_no_ext}'},
    }
    with pytest.raises(http.FetchFailure) as caught:
        collect_cookbook_registry(api_source, fetch_fn=lambda *a, **kw: raw_yaml, now=NOW)
    assert caught.value.code == 'host_not_allowed'


# ---------------------------------------------------------------------------
# Red-team 8: 120s budget degradation, B4 require_full equivalence & self-bodied contract, B9 schema
# ---------------------------------------------------------------------------

def test_new_adapter_120s_budget_exhaustion_skips_and_reuses_cache(tmp_path):
    cache_dir = tmp_path / 'cache'
    # Pre-seed cache for source 3 so budget exhaustion falls back cleanly to cached entries.
    cached_entry = {
        'id': 'https://c3.example.test/post-cached',
        'ts': '2026-12-18T12:00:00+08:00',
        'title': 'Cached Post From S3',
        'summary': 'Reused when 120s budget runs out.',
        'url': 'https://c3.example.test/post-cached',
        'image': None,
        'published_at_verified': False,
    }
    core._write_json(cache_dir / 's3-html.json', {
        'fetched_at': '2026-12-18T12:00:00+08:00',
        'url': 'https://c3.example.test/blog/',
        'entries': [cached_entry],
    })

    sources = [
        ('tools', {
            'id': 's1-html', 'name': 'S1', 'type': 'feed', 'url': 'https://c1.example.test/blog/',
            'article_hosts': ['c1.example.test'], 'adapter': 'html_list',
            'adapter_config': {'link_selector': 'a', 'url_pattern': r'/p/'},
        }),
        ('tools', {
            'id': 's2-html', 'name': 'S2', 'type': 'feed', 'url': 'https://c2.example.test/blog/',
            'article_hosts': ['c2.example.test'], 'adapter': 'html_list',
            'adapter_config': {'link_selector': 'a', 'url_pattern': r'/p/'},
        }),
        ('tools', {
            'id': 's3-html', 'name': 'S3', 'type': 'feed', 'url': 'https://c3.example.test/blog/',
            'article_hosts': ['c3.example.test'], 'adapter': 'html_list',
            'adapter_config': {'link_selector': 'a', 'url_pattern': r'/p/'},
        }),
        # Legacy RSS adapter after budget exhaustion MUST NOT be blocked by new-adapter budget.
        ('tools', {
            'id': 'legacy-rss', 'name': 'Legacy RSS', 'type': 'feed',
            'url': 'https://legacy.example.test/rss.xml',
        }),
    ]

    clock = [0.0]
    fetched_urls: list[str] = []

    def fake_get(url, now):
        fetched_urls.append(url)
        if 'c1.example.test' in url:
            clock[0] += 70.0
            return b'<a href="/p/1">S1 Post</a>'
        if 'c2.example.test' in url:
            clock[0] += 60.0  # total 130s >= 120s!
            return b'<a href="/p/2">S2 Post</a>'
        if 'legacy.example.test' in url:
            return (
                b'<rss version="2.0"><channel><title>L</title>'
                b'<item><title>Legacy OK</title><link>https://legacy.example.test/1</link>'
                b'<pubDate>Fri, 18 Dec 2026 10:00:00 +0000</pubDate></item></channel></rss>'
            )
        raise AssertionError(f'should have been skipped by budget: {url}')

    items, statuses = core.remote_items(
        sources, NOW, NOW - timedelta(days=14),
        fetch=True, cache=cache_dir, http_get=fake_get,
        new_adapter_budget_seconds=120.0,
        monotonic=lambda: clock[0],
    )
    by_sid = {s['id']: s for s in statuses}
    assert 'https://c3.example.test/blog/' not in fetched_urls
    assert 'https://legacy.example.test/rss.xml' in fetched_urls
    assert by_sid['s3-html']['status'] == 'cached'
    assert by_sid['s3-html']['budget_skipped'] is True
    assert by_sid['legacy-rss']['status'] == 'ok'
    assert any(i['id'] == 's3-html:https://c3.example.test/post-cached' for i in items)


def test_b4_require_full_sources_migration_is_100_percent_equivalent():
    expected_legacy_set = {
        'of-dollars-and-data',
        'liberty-street-economics',
        'conversable-economist',
        'chattymoney',
        'pekingnology',
        'net-interest',
        'mit-news-ai',
        'ieee-spectrum',
        'nasa-earth',
    }
    configured = require_full_source_ids()
    assert expected_legacy_set.issubset(configured)
    # Verify legacy sources without explicit adapter still infer github_trending / rss_atom.
    for ch in load_channels()['channels']:
        for src in ch['sources']:
            if 'adapter' not in src:
                expected_adapter = 'github_trending' if src['type'] == 'page' else 'rss_atom'
                assert source_adapter(src) == expected_adapter


def test_b4_self_bodied_adapter_contract_binds_body_and_skips_extraction(tmp_path, monkeypatch):
    blocks = [
        {'type': 'p', 'text': 'First synthetic notebook paragraph.'},
        {'type': 'pre', 'text': 'print("hello")'},
        {'type': 'p', 'text': 'Second synthetic notebook paragraph.'},
    ]
    item = {
        'id': 'sb:1', 'kind': 'news', 'channel': 'tools', 'source_id': 'sb', 'source_name': 'SB',
        'title': 'Self Bodied', 'summary': 'Short.', 'url': 'https://sb.example.test/1',
        'published_at': '2026-12-19T10:00:00+08:00', 'lang': 'en',
    }
    apply_self_bodied_blocks(item, blocks)
    assert item['body'] == blocks_text(blocks)
    assert item['web_body_source'] == 'article'
    assert is_self_bodied_item(item) is True

    # Through collect(), self-bodied items MUST skip apply_extraction (never fetch article URL).
    fake_channels = {
        'schema': 'rebang.channels/1',
        'channels': [{
            'slug': 'tools', 'name': '工具与项目', 'order': 1,
            'sources': [{
                'id': 'sb-src', 'name': 'SB Src', 'type': 'feed',
                'url': 'https://sb.example.test/feed.xml',
            }],
        }],
        'excluded_sources': [],
        'highlights': {'source_id': 'hot-daily', 'name': '今日重点'},
    }
    monkeypatch.setattr(core, 'load_channels', lambda: fake_channels)
    monkeypatch.setattr(core, 'telegram_sources', lambda: [])
    monkeypatch.setattr(core, 'parse_feed', lambda *a, **kw: [{
        'id': 'sb-1', 'ts': '2026-12-19T10:00:00+08:00', 'title': 'Self Bodied Post',
        'summary': 'Short teaser.', 'url': 'https://sb.example.test/post-1', 'image': None,
        'published_at_verified': True, 'feed_attribution': True, 'blocks': blocks,
    }])

    fetched = []

    def fake_get(url, now):
        fetched.append(url)
        if url.endswith('/feed.xml'):
            return b'<rss/>'
        raise AssertionError(f'self-bodied item must skip article extraction: {url}')

    env = core.collect(NOW, fetch=True, db=tmp_path / 'no.db', cache=tmp_path / 'cache',
                       http_get=fake_get, inbox_loader=lambda _: [], translator=None)
    assert fetched == ['https://sb.example.test/feed.xml']
    got_item = next(i for i in env['items'] if i['id'] == 'sb-src:sb-1')
    assert got_item['body'] == blocks_text(blocks)
    assert got_item['web_body_source'] == 'article'
    assert '_skip_extraction' not in got_item


def test_b9_schema_validates_type_adapter_adapter_config_group_and_lang_hint(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, 'HERE', tmp_path)

    def load_cfg(source_dict):
        schema._load.cache_clear()
        cfg = {'channels': [{'slug': 'tools', 'name': '工具', 'order': 1, 'sources': [source_dict]}], 'excluded_sources': []}
        (tmp_path / 'channels.json').write_text(json.dumps(cfg), encoding='utf-8')
        return schema.load_channels()

    try:
        # Valid full discovery + cookbook configs pass cleanly.
        valid_sitemap = {
            'id': 'ok-sm', 'name': 'OK Sitemap', 'type': 'feed',
            'url': 'https://ok.example.test/sitemap.xml',
            'article_hosts': ['ok.example.test'],
            'adapter': 'sitemap', 'source_group': 'official-blog', 'lang_hint': 'zh',
            'adapter_config': {
                'url_pattern': r'/news/', 'exclude_pattern': r'/jobs/',
                'since': '2026-12-19', 'initial_backfill_limit': 5, 'max_items_per_run': 5,
            },
        }
        assert load_cfg(valid_sitemap)['channels'][0]['sources'][0]['adapter'] == 'sitemap'

        valid_cb = {
            'id': 'ok-cb', 'name': 'OK Cookbook', 'type': 'feed',
            'url': 'https://raw.githubusercontent.com/org/repo/main/registry.yaml',
            'article_hosts': ['docs.example.test'],
            'adapter': 'cookbook_registry', 'source_group': 'cookbook',
            'adapter_config': {
                'since': '2026-12-19', 'initial_backfill_limit': 5,
                'render_url_template': 'https://docs.example.test/cookbook/{path_slug}',
            },
        }
        assert load_cfg(valid_cb)['channels'][0]['sources'][0]['adapter'] == 'cookbook_registry'

        # Invalid cases must all raise ContractError.
        invalid_cases = [
            # B9: type locked to feed | page
            ({'id': 'bad-type', 'type': 'cookbook', 'url': 'https://a.example.test/'}, r'type 无效'),
            # Invalid adapter
            ({'id': 'bad-ad', 'type': 'feed', 'url': 'https://a.example.test/', 'adapter': 'repo_tree'}, r'adapter 无效'),
            # Invalid source_group
            ({'id': 'bad-grp', 'type': 'feed', 'url': 'https://a.example.test/', 'source_group': 'random'}, r'source_group 无效'),
            # Invalid lang_hint (phase 1 only zh)
            ({'id': 'bad-lh', 'type': 'feed', 'url': 'https://a.example.test/', 'lang_hint': 'auto'}, r'lang_hint 无效'),
            # Unknown adapter_config key
            ({'id': 'bad-key', 'type': 'feed', 'url': 'https://a.example.test/', 'adapter_config': {'typo': True}}, r'未定义字段'),
            # Invalid since date
            ({'id': 'bad-since', 'type': 'feed', 'url': 'https://a.example.test/', 'adapter_config': {'since': '2026-02-30'}}, r'since'),
            # Invalid regex
            ({'id': 'bad-re', 'type': 'feed', 'url': 'https://a.example.test/', 'adapter_config': {'url_pattern': '[unclosed'}}, r'正则无效'),
            # B4 conflict: provides_blocks + require_full
            ({'id': 'bad-b4', 'type': 'feed', 'url': 'https://a.example.test/',
              'adapter_config': {'provides_blocks': True, 'require_full': True}}, r'禁止同时配置 require_full'),
            # Discovery adapter missing article_hosts
            ({'id': 'bad-hosts', 'type': 'feed', 'url': 'https://a.example.test/sitemap.xml', 'adapter': 'sitemap'}, r'article_hosts 不能为空'),
            # Cookbook missing render_url_template
            ({'id': 'bad-cb1', 'type': 'feed', 'url': 'https://raw.githubusercontent.com/a/b/main/registry.yaml',
              'article_hosts': ['docs.example.test'], 'adapter': 'cookbook_registry'}, r'render_url_template'),
            # Cookbook template host outside article_hosts
            ({'id': 'bad-cb2', 'type': 'feed', 'url': 'https://raw.githubusercontent.com/a/b/main/registry.yaml',
              'article_hosts': ['docs.example.test'], 'adapter': 'cookbook_registry',
              'adapter_config': {'render_url_template': 'https://evil.example.test/{path_slug}'}}, r'article_hosts 白名单'),
            # Cookbook template using disallowed format expression
            ({'id': 'bad-cb3', 'type': 'feed', 'url': 'https://raw.githubusercontent.com/a/b/main/registry.yaml',
              'article_hosts': ['docs.example.test'], 'adapter': 'cookbook_registry',
              'adapter_config': {'render_url_template': 'https://docs.example.test/{path.__class__}'}}, r'仅允许占位符'),
        ]
        for bad_src, pattern in invalid_cases:
            with pytest.raises(schema.ContractError, match=pattern):
                load_cfg(bad_src)
    finally:
        schema._load.cache_clear()


def test_apply_discovery_baseline_since_and_first_seen_rules(tmp_path):
    store = FirstSeenStore(tmp_path / 'fs.json')
    t1 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=BEIJING)
    entries = [
        {'url': 'https://a.example.test/dated-new', 'ts': '2026-12-18T08:00:00+08:00'},
        {'url': 'https://a.example.test/dated-old', 'ts': '2026-12-01T08:00:00+08:00'},
        {'url': 'https://a.example.test/lastmod-trap', 'ts': '2026-12-19T09:00:00+08:00', 'ts_from_lastmod': True},
        {'url': 'https://a.example.test/undated-2', 'ts': None},
        {'url': 'https://a.example.test/undated-3', 'ts': None},
    ]
    out = apply_discovery_baseline(
        entries,
        since='2026-12-15',
        initial_backfill_limit=2,
        first_seen_store=store,
        now=t1,
    )
    assert [e['url'] for e in out] == [
        'https://a.example.test/dated-new',
        'https://a.example.test/lastmod-trap',
        'https://a.example.test/undated-2',
    ]
    # ts_from_lastmod MUST be stripped and ts reset to None!
    assert out[1]['ts'] is None
    assert out[1]['needs_date_fallback'] is True
    assert out[1]['first_seen'] == '2026-12-19T10:00:00+08:00'
    # undated-3 exceeds initial_backfill_limit=2 and is recorded as baseline_only.
    assert store.get_entry('default', 'https://a.example.test/undated-3')['baseline_only'] is True


def test_end_to_end_collect_with_sitemap_html_list_and_cookbook_validates_envelope(tmp_path, monkeypatch):
    fake_channels = {
        'schema': 'rebang.channels/1',
        'channels': [{
            'slug': 'tools', 'name': '工具与项目', 'order': 1,
            'sources': [
                {
                    'id': 'sm-lab', 'name': 'Sitemap Lab', 'type': 'feed',
                    'url': 'https://sm.example.test/sitemap.xml',
                    'article_hosts': ['sm.example.test'],
                    'adapter': 'sitemap', 'source_group': 'official-blog',
                    'adapter_config': {'url_pattern': r'/news/', 'max_items_per_run': 5},
                },
                {
                    'id': 'hl-lab', 'name': 'HTML Lab', 'type': 'feed',
                    'url': 'https://hl.example.test/blog/',
                    'article_hosts': ['hl.example.test'],
                    'adapter': 'html_list', 'source_group': 'official-blog',
                    'adapter_config': {'link_selector': 'a.item', 'url_pattern': r'/blog/'},
                },
                {
                    'id': 'cb-lab', 'name': 'Cookbook Lab', 'type': 'feed',
                    'url': 'https://raw.githubusercontent.com/org/cb/main/registry.yaml',
                    'article_hosts': ['platform.claude.com'],
                    'adapter': 'cookbook_registry', 'source_group': 'cookbook',
                    'adapter_config': {
                        'since': '2026-12-01', 'initial_backfill_limit': 2,
                        'render_url_template': 'https://platform.claude.com/cookbook/{path_slug}',
                    },
                },
            ],
        }],
        'excluded_sources': [],
        'highlights': {'source_id': 'hot-daily', 'name': '今日重点'},
    }
    monkeypatch.setattr(schema, 'HERE', tmp_path)
    schema._load.cache_clear()
    (tmp_path / 'channels.json').write_text(json.dumps(fake_channels), encoding='utf-8')
    monkeypatch.setattr(core, 'telegram_sources', lambda: [])

    pages = {
        'https://sm.example.test/sitemap.xml': (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            b'<url><loc>https://sm.example.test/news/model-launch</loc><lastmod>2026-12-19T11:59:00Z</lastmod></url>'
            b'</urlset>'
        ),
        'https://sm.example.test/news/model-launch': _article_html(
            'Official Model Launch Announcement',
            'Synthetic launch post detailing benchmark accuracy and inference speedups.',
            meta_pub='2026-12-14T08:00:00Z',
        ),
        'https://hl.example.test/blog/': b'<html><body><a class="item" href="/blog/eval-notes">Evaluation Notes</a></body></html>',
        'https://hl.example.test/blog/eval-notes': _article_html(
            'Evaluation Notes',
            'Synthetic evaluation methodology discussing deterministic test suites.',
        ),
        'https://raw.githubusercontent.com/org/cb/main/registry.yaml': (
            FIX_DIR / 'claude_cookbooks_registry_sample.yaml'
        ).read_bytes(),
        'https://platform.claude.com/cookbook/managed-agents-data-analyst-agent': _article_html(
            'Build a data analyst agent with Claude Managed Agents',
            'Synthetic SSR cookbook tutorial walking through sandboxed CSV analysis.',
        ),
        'https://platform.claude.com/cookbook/managed-agents-cma-iterate-fix-failing-tests': _article_html(
            'Managed Agents tutorial: iterate on a failing test suite',
            'Synthetic SSR cookbook tutorial demonstrating iterative test repair.',
        ),
    }

    try:
        env = core.collect(
            NOW, fetch=True, db=tmp_path / 'no.db', cache=tmp_path / 'cache',
            http_get=lambda u, _: pages[u], inbox_loader=lambda _: [], translator=None,
        )
        assert validate_items_envelope(env) == []
        by_src = {i['source_id']: i for i in env['items'] if i['source_id'] in ('sm-lab', 'hl-lab')}
        # Sitemap entry upgraded its title from HTML and used <meta> date (2026-12-14), NOT lastmod (2026-12-19)!
        assert by_src['sm-lab']['title'] == 'Official Model Launch Announcement'
        assert by_src['sm-lab']['published_at'] == '2026-12-14T16:00:00+08:00'
        assert by_src['sm-lab']['web_body_source'] == 'article'
        # HTML list entry extracted body and got first_seen=NOW.
        assert by_src['hl-lab']['published_at'] == '2026-12-19T12:00:00+08:00'
        assert by_src['hl-lab']['web_body_source'] == 'article'
        # Cookbook entries rendered SSR URLs and extracted article blocks.
        cb_items = [i for i in env['items'] if i['source_id'] == 'cb-lab']
        assert len(cb_items) == 2
        assert all(i['web_body_source'] == 'article' for i in cb_items)
    finally:
        schema._load.cache_clear()


# ---------------------------------------------------------------------------
# Claude R1 Hard Gates G1-G4 & O4 Hardening Tests
# ---------------------------------------------------------------------------

def test_g1_cookbook_yaml_200kb_unclosed_quotes_is_linear_and_bounded():
    # 200KB unclosed single-quote AND double-quote samples must complete well under 1s (no O(N^2) hang).
    payload_lines = '\n'.join(f'    word{i:05d} ' + ('a' * 70) for i in range(2500))  # ~210 KB
    assert len(payload_lines.encode('utf-8')) >= 200 * 1024

    for quote in ("'", '"'):
        # 1) Standalone malformed entry -> rejects cleanly in < 1s.
        standalone = f"- title: {quote}unclosed\n{payload_lines}\n  path: examples/bad.ipynb\n  date: '2026-12-19'\n"
        t0 = time.monotonic()
        with pytest.raises(ValueError, match='no entries'):
            parse_registry_yaml(standalone)
        assert time.monotonic() - t0 < 1.0

        # 2) Valid entries surrounding a 200KB unclosed-quote entry -> drops only the invalid entry, keeps valid ones.
        mixed = (
            "- title: Valid Before\n  path: examples/before.ipynb\n  date: '2026-12-18'\n"
            f"- title: {quote}unclosed\n{payload_lines}\n  path: examples/bad.ipynb\n  date: '2026-12-19'\n"
            "- title: Valid After\n  path: examples/after.ipynb\n  date: '2026-12-19'\n"
        )
        t1 = time.monotonic()
        parsed = parse_registry_yaml(mixed)
        assert time.monotonic() - t1 < 1.0
        assert [e['path'] for e in parsed] == ['examples/before.ipynb', 'examples/after.ipynb']

    # Over-limit (> 64 lines) even if eventually closed -> marked invalid and skipped.
    over_lines = '\n'.join(f'    line {i}' for i in range(70))
    too_tall = (
        "- title: Good Item\n  path: examples/good.ipynb\n  date: '2026-12-19'\n"
        f"- title: 'start\n{over_lines}\n    end'\n  path: examples/tall.ipynb\n  date: '2026-12-19'\n"
    )
    parsed_tall = parse_registry_yaml(too_tall)
    assert [e['path'] for e in parsed_tall] == ['examples/good.ipynb']


def test_g2_parse_timestamp_overflow_and_year_bounds_and_bad_sitemap_lastmod():
    # Extreme dates that trigger astimezone() OverflowError or fall outside 1970..2100 MUST return None.
    for bad in (
        '9999-12-31T23:00:00-05:00',
        '0001-01-01T00:30:00+05:00',
        '1969-12-31T23:59:59+00:00',
        '2101-01-01T00:00:00+00:00',
        '1969-12-31',
        '2101-01-01',
    ):
        assert parse_timestamp(bad) is None
    assert parse_timestamp('2026-12-19T12:00:00+08:00') is not None

    # Article meta with overflowing date must cleanly return (None, False) instead of crashing.
    bad_html = '<meta property="article:published_time" content="9999-12-31T23:00:00-05:00"><p>Body</p>'
    assert extract_article_published_at(bad_html) == (None, False)

    # Sitemap mixing a bad overflowing lastmod with valid entries must parse cleanly without crashing.
    mixed_sitemap = b'''<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://lab.example.test/news/overflow</loc><lastmod>9999-12-31T23:00:00-05:00</lastmod></url>
      <url><loc>https://lab.example.test/news/underflow</loc><lastmod>0001-01-01T00:30:00+05:00</lastmod></url>
      <url><loc>https://lab.example.test/news/good</loc><lastmod>2026-12-18T10:00:00Z</lastmod></url>
    </urlset>'''
    entries = parse_sitemap(mixed_sitemap, allowed_hosts=['lab.example.test'])
    assert len(entries) == 3
    # Valid dated lastmod sorts ahead of invalid/overflowing lastmods.
    assert entries[0]['url'] == 'https://lab.example.test/news/good'


def test_g3_sitemapindex_mid_loop_budget_exhaustion_aborts_and_falls_back_to_cache(tmp_path):
    cache_dir = tmp_path / 'cache'
    core._write_json(cache_dir / 'sm-slow.json', {
        'fetched_at': '2026-12-18T12:00:00+08:00',
        'url': 'https://slow.example.test/sitemap.xml',
        'entries': [{
            'id': 'https://slow.example.test/news/cached-1',
            'ts': '2026-12-18T12:00:00+08:00',
            'title': 'Cached Fallback Item',
            'summary': 'Preserved on mid-source budget exhaustion.',
            'url': 'https://slow.example.test/news/cached-1',
            'image': None,
            'published_at_verified': False,
        }],
    })

    sitemap_index = b'''<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://slow.example.test/sm-1.xml</loc><lastmod>2026-12-19</lastmod></sitemap>
      <sitemap><loc>https://slow.example.test/sm-2.xml</loc><lastmod>2026-12-18</lastmod></sitemap>
      <sitemap><loc>https://slow.example.test/sm-3.xml</loc><lastmod>2026-12-17</lastmod></sitemap>
      <sitemap><loc>https://slow.example.test/sm-4.xml</loc><lastmod>2026-12-16</lastmod></sitemap>
    </sitemapindex>'''

    clock = [0.0]
    fetched: list[str] = []

    def slow_get(url, now):
        fetched.append(url)
        if url.endswith('/sitemap.xml'):
            clock[0] += 10.0
            return sitemap_index
        if url.endswith('/sm-1.xml'):
            clock[0] += 60.0
            return b'<urlset><url><loc>https://slow.example.test/news/1</loc></url></urlset>'
        if url.endswith('/sm-2.xml'):
            clock[0] += 55.0  # total 125s > 120s budget!
            return b'<urlset><url><loc>https://slow.example.test/news/2</loc></url></urlset>'
        raise AssertionError(f'budget exhausted; must not fetch {url}')

    sources = [
        ('tools', {
            'id': 'sm-slow', 'name': 'Slow Sitemap', 'type': 'feed',
            'url': 'https://slow.example.test/sitemap.xml',
            'article_hosts': ['slow.example.test'], 'adapter': 'sitemap',
            'adapter_config': {'url_pattern': r'/news/'},
        }),
        ('tools', {
            'id': 'after-slow', 'name': 'After Slow', 'type': 'feed',
            'url': 'https://after.example.test/blog/',
            'article_hosts': ['after.example.test'], 'adapter': 'html_list',
            'adapter_config': {'link_selector': 'a'},
        }),
    ]
    items, statuses = core.remote_items(
        sources, NOW, NOW - timedelta(days=14),
        fetch=True, cache=cache_dir, http_get=slow_get,
        new_adapter_budget_seconds=120.0,
        monotonic=lambda: clock[0],
    )
    assert fetched == [
        'https://slow.example.test/sitemap.xml',
        'https://slow.example.test/sm-1.xml',
        'https://slow.example.test/sm-2.xml',
    ]
    by_sid = {s['id']: s for s in statuses}
    assert by_sid['sm-slow']['status'] == 'cached'
    assert by_sid['sm-slow']['budget_skipped'] is True
    assert by_sid['after-slow']['budget_skipped'] is True
    assert any(i['id'] == 'sm-slow:https://slow.example.test/news/cached-1' for i in items)


def test_g4_child_sitemap_failure_and_recovery_never_backfills_history(tmp_path):
    sitemap_index = b'''<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://lab.example.test/sm-a.xml</loc><lastmod>2026-12-19</lastmod></sitemap>
      <sitemap><loc>https://lab.example.test/sm-b.xml</loc><lastmod>2026-12-18</lastmod></sitemap>
    </sitemapindex>'''
    sm_a = b'''<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://lab.example.test/news/a-1</loc><lastmod>2026-12-19</lastmod></url>
      <url><loc>https://lab.example.test/news/a-2</loc><lastmod>2026-12-18</lastmod></url>
    </urlset>'''
    sm_b_history = b'''<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://lab.example.test/news/b-old-1</loc><lastmod>2026-10-01</lastmod></url>
      <url><loc>https://lab.example.test/news/b-old-2</loc><lastmod>2026-09-01</lastmod></url>
      <url><loc>https://lab.example.test/news/b-old-3</loc><lastmod>2026-08-01</lastmod></url>
    </urlset>'''
    sm_b_with_new = b'''<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://lab.example.test/news/b-brand-new</loc><lastmod>2026-12-19</lastmod></url>
      <url><loc>https://lab.example.test/news/b-old-1</loc><lastmod>2026-10-01</lastmod></url>
      <url><loc>https://lab.example.test/news/b-old-2</loc><lastmod>2026-09-01</lastmod></url>
      <url><loc>https://lab.example.test/news/b-old-3</loc><lastmod>2026-08-01</lastmod></url>
    </urlset>'''

    source = {
        'id': 'g4-lab', 'name': 'G4 Lab', 'type': 'feed',
        'url': 'https://lab.example.test/sitemap.xml',
        'article_hosts': ['lab.example.test'], 'adapter': 'sitemap',
        'adapter_config': {'url_pattern': r'/news/', 'initial_backfill_limit': 5, 'max_items_per_run': 5},
    }
    store_path = tmp_path / 'first_seen.json'
    t1 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=BEIJING)
    t2 = t1 + timedelta(hours=1)
    t3 = t1 + timedelta(hours=2)

    # T1: child A succeeds, child B fails -> under N1, healthy child A admits its URLs normally,
    # while failed child B is persisted in failed_sitemaps.
    store1 = FirstSeenStore(store_path)

    def fetch_t1(url, **kw):
        if url.endswith('/sitemap.xml'):
            return sitemap_index
        if url.endswith('/sm-a.xml'):
            return sm_a
        raise http.FetchFailure('http_5xx')

    out1 = collect_sitemap(source, fetch_fn=fetch_t1, now=t1, first_seen_store=store1)
    store1.save()
    assert [e['url'] for e in out1] == [
        'https://lab.example.test/news/a-1',
        'https://lab.example.test/news/a-2',
    ]
    assert 'https://lab.example.test/sm-b.xml' in store1.failed_sitemaps('g4-lab')

    # T2: child B recovers -> B's historical URLs MUST NOT be admitted (recorded as baseline_only)!
    store2 = FirstSeenStore(store_path)

    def fetch_t2(url, **kw):
        if url.endswith('/sitemap.xml'):
            return sitemap_index
        if url.endswith('/sm-a.xml'):
            return sm_a
        return sm_b_history

    out2 = collect_sitemap(source, fetch_fn=fetch_t2, now=t2, first_seen_store=store2)
    store2.save()
    assert [e['url'] for e in out2] == [
        'https://lab.example.test/news/a-1',
        'https://lab.example.test/news/a-2',
    ]
    for old_b in ('b-old-1', 'b-old-2', 'b-old-3'):
        assert store2.get_entry('g4-lab', f'https://lab.example.test/news/{old_b}')['baseline_only'] is True
    assert 'https://lab.example.test/sm-b.xml' not in store2.failed_sitemaps('g4-lab')

    # T3: child B publishes a genuinely new article -> admitted with first_seen=T3 while history stays suppressed!
    store3 = FirstSeenStore(store_path)

    def fetch_t3(url, **kw):
        if url.endswith('/sitemap.xml'):
            return sitemap_index
        if url.endswith('/sm-a.xml'):
            return sm_a
        return sm_b_with_new

    out3 = collect_sitemap(source, fetch_fn=fetch_t3, now=t3, first_seen_store=store3)
    store3.save()
    by_url_3 = {e['url']: e for e in out3}
    assert 'https://lab.example.test/news/b-brand-new' in by_url_3
    assert by_url_3['https://lab.example.test/news/b-brand-new']['first_seen'] == '2026-12-19T12:00:00+08:00'
    for old_b in ('b-old-1', 'b-old-2', 'b-old-3'):
        assert f'https://lab.example.test/news/{old_b}' not in by_url_3


def test_o4_first_seen_corrupt_backup_and_pid_atomic_write(tmp_path, capsys, monkeypatch):
    store_path = tmp_path / 'first_seen.json'
    store_path.write_text('{corrupt json!!!', encoding='utf-8')

    store = FirstSeenStore(store_path)
    err = capsys.readouterr().err
    backup = tmp_path / 'first_seen.json.corrupt'
    assert backup.is_file()
    assert backup.read_text(encoding='utf-8') == '{corrupt json!!!'
    assert 'corrupt store' in err

    # Verify atomic temp filename includes current PID.
    replaced: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def spy_replace(src, dst):
        replaced.append((Path(src), Path(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr(os, 'replace', spy_replace)
    store.record('src-a', 'https://a.example.test/1', '2026-12-19T12:00:00+08:00')
    store.save()
    assert len(replaced) == 1
    assert f'.{os.getpid()}.tmp' in replaced[0][0].name
    assert replaced[0][1] == store_path

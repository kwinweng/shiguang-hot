"""item:847 07:05 URL 契约校验失败（dw-zh 全角空格 U+3000 及同类全路径）离线回归测试。

覆盖：
1. 07:05 实况复现：dw-zh RSS 条目 URL 路径含 U+3000 全角空格（`\\u3000`），实时解析与旧缓存恢复均须
   编码为 `%E3%80%80` 并 0 报错通过 `validate_items_envelope`，同时保留原有效链接不丢数据。
2. 同类边界：相对 URL、protocol-relative 空协议 URL、javascript:/data:/mailto:/ftp:/file:、
   含空格（ASCII/U+3000/U+00A0）、host/scheme 含空格、控制符/换行/反斜杠、坏端口/坏 IPv6、正常样本放行。
3. 全链路契约防护：top-level url / image / provides_blocks / cached blocks / tgmeta (quote & tg.media & avatar)
   / extract cached blocks / html_list malformed href / bloggers feed url & enclosure。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from rebang.bloggers.feed import feed_posts
from rebang.contract import ITEMS_SCHEMA, load_bloggers, sanitize_http_url, validate_item, validate_items_envelope
from rebang.contract.schema import _is_url
from rebang.extract import _apply_hit
from rebang.ingest.adapters.html_list_sitemap import parse_html_list
from rebang.ingest.core import _http_url, _resolve_link, _valid_http, parse_feed, remote_items, source_table, telegram_items
from rebang.tgmeta import merge_meta, parse_channel_info, parse_page

BEIJING = ZoneInfo('Asia/Shanghai')
NOW = datetime(2026, 12, 20, 7, 5, tzinfo=BEIJING)

DW_LIVE_RAW_URL = (
    'https://www.dw.com/zh/涉达赖喇嘛戏服争议\u3000《沙丘3》中国首映取消'
    '/a-80266270?maca=chi-rss-chi-all-1127-xml-mrss'
)
DW_LIVE_ENCODED_URL = (
    'https://www.dw.com/zh/涉达赖喇嘛戏服争议%E3%80%80《沙丘3》中国首映取消'
    '/a-80266270?maca=chi-rss-chi-all-1127-xml-mrss'
)


def _dw_rss_xml(link: str, *, item_id: str = '80266270', image_url: str | None = None) -> bytes:
    media = f'<media:thumbnail url="{image_url}"/>' if image_url else ''
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
  <channel>
    <title>DW 中文</title>
    <item>
      <guid>{item_id}</guid>
      <title>涉达赖喇嘛戏服争议 《沙丘3》中国首映取消</title>
      <link>{link}</link>
      <pubDate>Sat, 19 Dec 2026 13:46:00 +0000</pubDate>
      <description>测试合成摘要内容，验证含全角空格的官方链接被安全编码并保留。</description>
      {media}
    </item>
  </channel>
</rss>""".encode('utf-8')


# ---------- 1. 07:05 实况样本精确复现（实时拉取 + 旧缓存恢复） ----------


def test_dw_zh_u3000_url_repro_fresh_fetch_and_contract_pass(tmp_path: Path):
    """实况样本 dw-zh:80266270 URL 路径含 U+3000，解析后必须编码为 %E3%80%80 并通过契约校验。"""
    assert not _is_url(DW_LIVE_RAW_URL)
    assert _is_url(DW_LIVE_ENCODED_URL)

    channel, cfg = source_table()['dw-zh']
    xml = _dw_rss_xml(DW_LIVE_RAW_URL)
    items, statuses = remote_items(
        [(channel, cfg)],
        NOW,
        NOW - timedelta(days=14),
        fetch=True,
        cache=tmp_path / 'cache',
        http_get=lambda url, now: xml,
    )
    assert statuses[0]['status'] == 'ok'
    assert len(items) == 1
    assert items[0]['id'] == 'dw-zh:80266270'
    assert items[0]['url'] == DW_LIVE_ENCODED_URL

    envelope = {
        'schema': ITEMS_SCHEMA,
        'producer': 'ingest',
        'generated_at': NOW.isoformat(timespec='seconds'),
        'items': items,
        'sources': statuses,
    }
    assert validate_items_envelope(envelope) == []


def test_dw_zh_u3000_url_repro_legacy_cache_no_fetch_still_passes(tmp_path: Path):
    """即使旧缓存文件里已落盘含原始 U+3000 的 URL，--no-fetch 读缓存仍须清洗并通过契约。"""
    channel, cfg = source_table()['dw-zh']
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / 'dw-zh.json').write_text(
        json.dumps({
            'fetched_at': NOW.isoformat(timespec='seconds'),
            'url': cfg['url'],
            'entries': [{
                'id': '80266270',
                'ts': '2026-12-19T21:46:00+08:00',
                'title': '涉达赖喇嘛戏服争议 《沙丘3》中国首映取消',
                'summary': '测试合成摘要。',
                'url': DW_LIVE_RAW_URL,
                'image': 'https://static.dw.com/image/hero\u30001.jpg',
                'published_at_verified': True,
                'feed_attribution': False,
            }],
        }, ensure_ascii=False),
        encoding='utf-8',
    )
    items, statuses = remote_items(
        [(channel, cfg)],
        NOW,
        NOW - timedelta(days=14),
        fetch=False,
        cache=cache_dir,
        http_get=None,
    )
    assert statuses[0]['status'] == 'cached'
    assert len(items) == 1
    assert items[0]['url'] == DW_LIVE_ENCODED_URL
    assert items[0]['image'] == {'url': 'https://static.dw.com/image/hero%E3%80%801.jpg'}
    envelope = {
        'schema': ITEMS_SCHEMA,
        'producer': 'ingest',
        'generated_at': NOW.isoformat(timespec='seconds'),
        'items': items,
        'sources': statuses,
    }
    assert validate_items_envelope(envelope) == []


# ---------- 2. sanitize_http_url / _valid_http / _http_url / _resolve_link 边界矩阵 ----------


@pytest.mark.parametrize('raw,base,expected', [
    # 正常样本原样放行（不双重编码、不改已有参数）
    ('https://example.com/news/2026/story?a=1&b=%2F#top', '', 'https://example.com/news/2026/story?a=1&b=%2F#top'),
    ('http://example.com:8080/a', '', 'http://example.com:8080/a'),
    ('https://www.dw.com/zh/中美贸易依然紧绷/a-80266531', '', 'https://www.dw.com/zh/中美贸易依然紧绷/a-80266531'),
    ('  \nhttps://example.com/trimmed\n  ', '', 'https://example.com/trimmed'),
    ('HTTPS://example.com/UpperScheme', '', 'https://example.com/UpperScheme'),
    # 含合法空白分隔符（Zs：ASCII 空格、全角空格 U+3000、NBSP U+00A0）仅在 path/query/fragment 编码
    (DW_LIVE_RAW_URL, '', DW_LIVE_ENCODED_URL),
    ('https://example.com/posts/my story.html?q=hello world#sec 1', '',
     'https://example.com/posts/my%20story.html?q=hello%20world#sec%201'),
    ('https://example.com/a\u00a0b', '', 'https://example.com/a%C2%A0b'),
    # 相对 URL（带 base 解析，不带 base 置空）
    ('/zh/涉达赖喇嘛戏服争议\u3000测试/a-1', 'https://www.dw.com/xml/rss-chi-all',
     'https://www.dw.com/zh/涉达赖喇嘛戏服争议%E3%80%80测试/a-1'),
    ('2026/my post.html', 'https://blog.example.com/feed/index.xml',
     'https://blog.example.com/feed/2026/my%20post.html'),
    ('?page=2', 'https://blog.example.com/news', 'https://blog.example.com/news?page=2'),
    ('/relative/no-base', '', ''),
    ('relative/no-base.html', '', ''),
    ('#only-fragment', 'https://example.com/page', ''),
    # 空协议 / protocol-relative URL
    ('//cdn.example.com/story', 'https://news.example.com/feed.xml', 'https://cdn.example.com/story'),
    ('//cdn.example.com/my story', 'https://news.example.com/feed.xml', 'https://cdn.example.com/my%20story'),
    ('//cdn.example.com/story', '', ''),
    ('//', 'https://news.example.com/feed.xml', ''),
    ('///no-host', 'https://news.example.com/feed.xml', ''),
    ('://example.com/story', 'https://news.example.com/feed.xml', ''),
    ('123:not-a-scheme', 'https://news.example.com/feed.xml', ''),
])
def test_sanitize_http_url_valid_and_relative_cases(raw, base, expected):
    got = sanitize_http_url(raw, base)
    assert got == expected
    assert _is_url(got)
    assert _resolve_link(raw, base) == expected


@pytest.mark.parametrize('bad_url', [
    '',
    '   ',
    None,
    123,
    'javascript:alert(1)',
    'JAVASCRIPT:alert(1)',
    '  javascript:alert(1)',
    'java\tscript:alert(1)',
    'java\nscript:alert(1)',
    'java script:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    'data:image/svg+xml;base64,PHN2Zz4=',
    'mailto:editor@example.com',
    'tel:+8613800138000',
    'ftp://files.example.com/a.zip',
    'file:///etc/passwd',
    'vbscript:msgbox(1)',
    'https://',
    'http:///missing-host',
    'https://[broken',
    'https://example.com:0/path',
    'https://example.com:99999/path',
    'https://example.com:abc/path',
    'https://exam ple.com/path',
    'https://example.com\u3000/path',
    'ht tps://example.com/path',
    'https://example.com/a\\b',
    'https://example.com/a\tb',
    'https://example.com/a\nb',
    'https://example.com/a\rb',
    'https://example.com/a\r\nX-Inject: 1',
    'https://example.com/a\x00b',
    'https://example.com/a\x7fb',
    'https://example.com/a\u2028b',
    'https://example.com/a\u2029b',
    '/rel/a\\b',
    '/rel/a\nb',
    '//bad host/path',
])
def test_sanitize_http_url_rejects_unsafe_and_malformed_urls(bad_url):
    assert sanitize_http_url(bad_url, 'https://news.example.com/feed.xml') == ''
    assert _http_url(bad_url) == ''
    assert _valid_http(bad_url) is False


def test_valid_http_strictly_matches_schema_is_url():
    assert _valid_http('https://example.com/ok') is True
    assert _valid_http('http://example.com/ok', schemes=('https',)) is False
    for bad in (
        DW_LIVE_RAW_URL,
        'https://example.com/has space',
        ' https://example.com/leading-space',
        'https://example.com/trailing-space ',
        'https://example.com:0/a',
        'https://example.com:abc/a',
        'https://example.com/a\\b',
        'https://example.com/a\nb',
    ):
        assert _is_url(bad, allow_empty=False) is False
        assert _valid_http(bad) is False


# ---------- 3. 同类全路径排查：RSS/provides_blocks / cached blocks / tgmeta / extract / html_list / bloggers ----------


def test_parse_feed_sanitizes_links_images_and_provides_blocks_end_to_end(tmp_path: Path):
    """RSS/Atom 的 link、image、provides_blocks 含相对/含空格/危险 URL 时全部安全清洗且契约 0 错。"""
    long_p = '这是一段足够长的合成正文段落，用于满足 provides_blocks 的最小字数门槛，避免被判定为过短而回退。' * 8
    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>Test Feed</title>
    <item>
      <guid>g-bad-scheme</guid>
      <title>恶意协议链接仍保留条目但置空 url</title>
      <link>javascript:alert(1)</link>
      <pubDate>Sat, 19 Dec 2026 14:00:00 +0000</pubDate>
      <enclosure url="data:image/png;base64,AAAA" type="image/png"/>
      <description>摘要</description>
      <content:encoded><![CDATA[
        <p>{long_p}</p>
        <img src="javascript:alert(1)" alt="bad1"/>
        <img src="https://cdn.example.com/has space.jpg" alt="bad2"/>
        <img src="/assets/valid-photo.jpg" alt="rel-resolved"/>
      ]]></content:encoded>
    </item>
    <item>
      <guid>g-rel-link</guid>
      <title>相对链接与相对封面图按基准解析</title>
      <link>/articles/hello world.html</link>
      <pubDate>Sat, 19 Dec 2026 13:00:00 +0000</pubDate>
      <enclosure url="/media/cover\u30001.jpg" type="image/jpeg"/>
      <description>摘要二</description>
    </item>
    <item>
      <guid>g-mailto</guid>
      <title>mailto 链接安全置空</title>
      <link>mailto:news@example.com</link>
      <pubDate>Sat, 19 Dec 2026 12:00:00 +0000</pubDate>
      <enclosure url="https://cdn.example.com:0/bad-port.jpg" type="image/jpeg"/>
      <description>摘要三</description>
    </item>
  </channel>
</rss>""".encode('utf-8')

    entries = {
        e['id']: e
        for e in parse_feed(rss_xml, 'https://tech.meituan.com/rss.xml', provides_blocks=True)
    }
    assert entries['g-bad-scheme']['url'] == ''
    assert entries['g-bad-scheme']['image'] is None
    img_blocks = [b for b in entries['g-bad-scheme']['blocks'] if b['type'] == 'img']
    assert img_blocks == [{'type': 'img', 'src': 'https://tech.meituan.com/assets/valid-photo.jpg', 'alt': 'rel-resolved'}]

    assert entries['g-rel-link']['url'] == 'https://tech.meituan.com/articles/hello%20world.html'
    assert entries['g-rel-link']['image'] == 'https://tech.meituan.com/media/cover%E3%80%801.jpg'

    assert entries['g-mailto']['url'] == ''
    assert entries['g-mailto']['image'] is None

    # 整条链路进入 remote_items + validate_items_envelope
    channel, cfg = source_table()['meituan-tech']
    items, statuses = remote_items(
        [(channel, cfg)],
        NOW,
        NOW - timedelta(days=14),
        fetch=True,
        cache=tmp_path / 'cache',
        http_get=lambda url, now: rss_xml,
    )
    assert len(items) == 3
    envelope = {
        'schema': ITEMS_SCHEMA,
        'producer': 'ingest',
        'generated_at': NOW.isoformat(timespec='seconds'),
        'items': items,
        'sources': statuses,
    }
    assert validate_items_envelope(envelope) == []


def test_remote_items_ignores_cached_blocks_with_invalid_img_src(tmp_path: Path):
    """旧缓存里若残留含非法 img.src 的 blocks，不得原样注入 item 导致契约校验失败。"""
    channel, cfg = source_table()['wallstreetcn']
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / 'wallstreetcn.json').write_text(
        json.dumps({
            'fetched_at': NOW.isoformat(timespec='seconds'),
            'url': cfg['url'],
            'entries': [{
                'id': 'bad-cached-block',
                'ts': '2026-12-19T20:00:00+08:00',
                'title': '旧缓存坏图块兜底测试',
                'summary': '正文摘要。',
                'url': 'https://wallstreetcn.com/articles/1',
                'image': 'https://cdn.example.com/a\nb.jpg',
                'blocks': [
                    {'type': 'p', 'text': '一段正文。'},
                    {'type': 'img', 'src': 'javascript:alert(1)'},
                ],
            }],
        }, ensure_ascii=False),
        encoding='utf-8',
    )
    items, statuses = remote_items(
        [(channel, cfg)],
        NOW,
        NOW - timedelta(days=14),
        fetch=False,
        cache=cache_dir,
        http_get=None,
    )
    assert len(items) == 1
    assert 'blocks' not in items[0]
    assert items[0]['image'] is None
    assert validate_item(items[0]) == []


def test_tgmeta_and_telegram_items_sanitize_quote_media_and_avatar(tmp_path: Path):
    """tgmeta 抓取及缓存回放中，quote.url / tg.media / avatar 含坏 URL 全部安全清洗并通过契约。"""
    html = """
    <div class="tgme_channel_info_header">
      <meta property="og:image" content="https://cdn.telesco.pe/avatar bad.jpg"/>
    </div>
    <div class="tgme_widget_message" data-post="reorx_share/101">
      <div class="tgme_widget_message_forwarded_from">
        <a class="tgme_widget_message_forwarded_from_name" href="https://t.me/chan/a\u3000b">某频道</a>
      </div>
      <div class="tgme_widget_message_text">合成转发消息正文</div>
      <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn.telesco.pe/file/bad\nimg.jpg')"></a>
      <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn.telesco.pe/file/ok photo.jpg')"></a>
      <span class="tgme_widget_message_date"><time datetime="2026-12-19T12:00:00+00:00"></time></span>
    </div>
    <div class="tgme_widget_message" data-post="reorx_share/102">
      <a class="tgme_widget_message_reply" href="https://">
        <span class="tgme_widget_message_author_name">原帖</span>
        <div class="js-message_reply_text">被引用的消息</div>
      </a>
      <div class="tgme_widget_message_text">回复消息正文</div>
      <span class="tgme_widget_message_date"><time datetime="2026-12-19T13:00:00+00:00"></time></span>
    </div>
    """
    info = parse_channel_info(html)
    assert info.get('avatar') == 'https://cdn.telesco.pe/avatar%20bad.jpg'

    parsed = parse_page(html)
    assert parsed[101]['forward']['url'] == 'https://t.me/chan/a%E3%80%80b'
    assert parsed[101]['media'] == [{'type': 'image', 'url': 'https://cdn.telesco.pe/file/ok%20photo.jpg'}]
    assert parsed[102]['reply']['url'] == ''

    # 模拟旧缓存里含有坏 URL 的 tgmeta
    dirty_cached_meta = {
        'reorx_share/101': {
            'text': '合成转发消息正文',
            'forward': {'name': '某频道', 'url': 'javascript:alert(1)'},
            'media': [
                {'type': 'image', 'url': 'https://cdn.telesco.pe/a\nb.jpg'},
                {'type': 'video', 'url': 'https://cdn.telesco.pe/v 1.mp4', 'preview_url': 'data:image/gif;base64,AA'},
            ],
            'fetched_at': NOW.isoformat(timespec='seconds'),
        },
    }
    merged = merge_meta(dirty_cached_meta['reorx_share/101'])
    assert merged['quote']['url'] == ''
    assert merged['tg']['media'] == [{'type': 'video', 'url': 'https://cdn.telesco.pe/v%201.mp4'}]

    db_path = tmp_path / 'synthetic_tg.db'
    con = sqlite3.connect(db_path)
    con.execute('create table msg(ch text, id int, ts text, text text)')
    con.execute('insert into msg values(?,?,?,?)',
                ('reorx_share', 101, '2026-12-19T20:00:00+08:00', '合成转发消息正文'))
    con.commit()
    con.close()

    tg_cfg = {'id': 'reorx_share', 'handle': 'reorx_share', 'name': 'Reorx', 'type': 'telegram'}
    items, _ = telegram_items(
        db_path, tmp_path, [(None, tg_cfg)], NOW, NOW - timedelta(days=14),
        tgmeta=dirty_cached_meta,
        tgmeta_channels={'reorx_share': {'avatar': 'https://cdn.telesco.pe/bad\navatar.jpg'}},
    )
    assert len(items) == 1
    assert items[0]['blogger']['avatar'] is None
    assert validate_item(items[0]) == []


def test_extract_apply_hit_drops_invalid_cached_img_blocks():
    """extract 缓存若残留非法 img.src，_apply_hit 必须过滤掉坏图块且不把坏图写进 item.image。"""
    long_body = '合成正文内容段落，长度足够满足正文抽取最短要求，用来验证坏图块被剔除而文字完整保留。' * 12
    item = {
        'id': 'dw-zh:1',
        'kind': 'news',
        'channel': 'current',
        'source_id': 'dw-zh',
        'source_name': '德国之声中文',
        'title': '测试标题',
        'summary': '简短摘要',
        'url': 'https://www.dw.com/zh/story/a-1',
        'image': None,
        'published_at': NOW.isoformat(timespec='seconds'),
        'lang': 'zh',
        'translated': False,
        'body_status': 'unknown',
    }
    hit = {
        'ok': True,
        'body': long_body,
        'blocks': [
            {'type': 'img', 'src': 'https://cdn.example.com/has space.jpg'},
            {'type': 'img', 'src': 'javascript:alert(1)'},
            {'type': 'p', 'text': long_body},
            {'type': 'img', 'src': 'https://cdn.example.com/good.jpg', 'width': 800, 'height': 600},
        ],
    }
    assert _apply_hit(item, hit) is True
    assert [b['src'] for b in item['blocks'] if b['type'] == 'img'] == ['https://cdn.example.com/good.jpg']
    assert item['image'] == {'url': 'https://cdn.example.com/good.jpg', 'width': 800, 'height': 600}
    assert validate_item(item) == []


def test_parse_html_list_skips_malformed_ipv6_href_without_crashing():
    """html_list 页面中出现畸形 IPv6 href 时不抛 ValueError，正常文章链接照常产出。"""
    html = """
    <main>
      <a href="https://[broken"><h2>Broken IPv6</h2></a>
      <a href="javascript:alert(1)"><h2>JS</h2></a>
      <a href="/engineering/good-post"><h2>Valid Post</h2></a>
    </main>
    """
    entries = parse_html_list(
        html,
        base_url='https://www.anthropic.com/engineering',
        allowed_hosts=['anthropic.com'],
        url_pattern=r'^https://(www\.)?anthropic\.com/engineering/[^/?#]+$',
    )
    assert [e['url'] for e in entries] == ['https://www.anthropic.com/engineering/good-post']


def test_bloggers_feed_posts_sanitizes_article_url_and_enclosure():
    """博主订阅 feed_posts 遇到含空格/相对/恶意协议的 link 与 enclosure 必须满足契约校验。"""
    blog = next(p for p in load_bloggers()['platforms'] if p['id'] == 'blog')
    account = next(a for a in blog['accounts'] if a['handle'] == 'simonw')
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <item>
      <guid>s-1</guid>
      <title>含全角空格的博客链接</title>
      <link>https://simonwillison.net/2026/Dec/19/hello\u3000world/</link>
      <pubDate>Sat, 19 Dec 2026 12:00:00 +0000</pubDate>
      <enclosure url="https://simonwillison.net/img/hero bad.png" type="image/png"/>
      <description>摘要一</description>
    </item>
    <item>
      <guid>s-2</guid>
      <title>相对链接与坏封面图</title>
      <link>/2026/Dec/19/relative-post/</link>
      <pubDate>Sat, 19 Dec 2026 11:00:00 +0000</pubDate>
      <enclosure url="javascript:alert(1)" type="image/png"/>
      <description>摘要二</description>
    </item>
    <item>
      <guid>s-3</guid>
      <title>mailto 链接置空</title>
      <link>mailto:simon@example.com</link>
      <pubDate>Sat, 19 Dec 2026 10:00:00 +0000</pubDate>
      <enclosure url="https://simonwillison.net/a&#10;b.png" type="image/png"/>
      <description>摘要三</description>
    </item>
  </channel>
</rss>""".encode('utf-8')
    posts = feed_posts(xml, blog, account, NOW.isoformat(timespec='seconds'))
    assert len(posts) == 3
    by_title = {p['title']: p for p in posts}
    assert by_title['含全角空格的博客链接']['url'] == 'https://simonwillison.net/2026/Dec/19/hello%E3%80%80world/'
    assert by_title['含全角空格的博客链接']['image'] == {'url': 'https://simonwillison.net/img/hero%20bad.png'}
    assert by_title['相对链接与坏封面图']['url'] == 'https://simonwillison.net/2026/Dec/19/relative-post/'
    assert by_title['相对链接与坏封面图']['image'] is None
    assert by_title['mailto 链接置空']['url'] == ''
    assert by_title['mailto 链接置空']['image'] is None
    for post in posts:
        assert validate_item(post) == []

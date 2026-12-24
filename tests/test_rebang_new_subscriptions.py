"""Synthetic source → translation cache → public build, without network or production data."""
import json
from email.utils import format_datetime
from importlib import import_module
from urllib.parse import parse_qs, urlsplit

import pytest

from rebang.bloggers import run as collector
from rebang.bloggers.feed import FeedError, feed_posts
from rebang.bloggers.subscriptions import public_preview, translate_preview
from rebang.contract import load_bloggers
from rebang.site import builder
from rebang.translate import Cache, Translator, list_pending
from tests.rebang_site_testdata import NOW, envelope


def rss(title, url, description, body='This full English body must never be exposed.'):
    return f'''<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><item>
    <title>{title}</title><link>{url}</link><pubDate>{format_datetime(NOW)}</pubDate>
    <description>{description}</description><content:encoded>{body}</content:encoded>
    </item></channel></rss>'''.encode()


def accounts():
    return {a['handle']: (p, a) for p in load_bloggers()['platforms'] for a in p['accounts']}


def test_public_build_requires_both_translated_preview_fields_and_preserves_native_post(tmp_path, monkeypatch):
    p, a = accounts()['interconnects']
    [raw] = feed_posts(rss('New English headline', 'https://example.com/new', 'An English abstract.'), p, a, NOW.isoformat())
    lp, la = accounts()['simonw']
    [native] = feed_posts(rss('旧中文标题', raw['url'], '旧中文摘要。', '这是原生中文正文。'), lp, la, NOW.isoformat())
    tr = {'title': '中文标题', 'summary': '', 'engine': 'fixture', 'label': '机器翻译'}
    inp = tmp_path / 'input'
    inp.mkdir()
    archived = []
    monkeypatch.setattr(builder, '_run_archive', lambda items, *_: archived.extend(items))
    for index, translation in enumerate((None, tr, {**tr, 'summary': raw['summary']}, {**tr, 'summary': '中文摘要。'})):
        candidate = dict(raw, translated=bool(translation), translation=translation) if translation else dict(raw)
        (inp / 'in.json').write_text(json.dumps(envelope([native, candidate])))
        out = tmp_path / f'out-{index}'
        archived.clear()
        builder.build(out, inp, now=NOW, hot_archive_dir=tmp_path / 'hot')
        data = json.loads((out / 'data/bloggers.json').read_text())
        assert data['items'] == []
        blog_page = json.loads((out / 'data/blogger/blog/all/page-1.json').read_text())
        published = {item['id']: item for item in blog_page['items']}
        assert published[native['id']]['body'] == native['body']
        assert any(a['handle'] == 'interconnects' for p in data['platforms'] for a in p['accounts'])
        assert raw['id'] in {row['id'] for row in archived}
        assert (raw['id'] in published) == (index == 3)
        assert (raw['id'] in (out / 'data/id-index.json').read_text()) == (index == 3)
        if index == 3:
            item = published[raw['id']]
            assert item['source_name'] == 'Interconnects' and item['url'] == raw['url']
            assert item['body'] == '' and item['blocks'] == []
            assert item['translation']['title'] == '中文标题'
            assert item['translation']['summary'] == '中文摘要。'
            assert 'full English body' not in (out / 'data/bloggers.json').read_text()


def test_prusa_uses_feed_summary_only_and_daring_fireball_filters_link_posts():
    p, a = accounts()['prusa-blog']
    [prusa] = feed_posts(rss('Print news', 'https://example.com/prusa', 'Feed-only summary'), p, a, NOW.isoformat())
    assert prusa['summary'] == 'Feed-only summary' and prusa['body'] == ''
    [no_description] = feed_posts(rss('Print news', 'https://example.com/prusa', ''), p, a, NOW.isoformat())
    assert no_description['summary'] == '' and no_description['body'] == ''
    p, a = accounts()['daring-fireball']
    for url in ('https://example.com/linked', 'https://daringfireball.net/thetalkshow/2026/12/episode'):
        assert not feed_posts(rss('Linked item', url, 'A quoted teaser.'), p, a, NOW.isoformat())
    assert feed_posts(rss('Editorial', 'https://daringfireball.net/2026/12/editorial', 'Independent review.'), p, a, NOW.isoformat())


def test_retry_chinese_skip_queue_and_latent_last(tmp_path):
    cfg = accounts()
    tags = ('latent-space', 'toodaylab', 'interconnects')
    sources = {cfg[tag][1]['feed']: tag for tag in tags}
    attempts = []

    def http(url):
        tag = sources.get(url)
        if tag is None:
            raise FeedError('network')
        if tag == 'toodaylab' and tag not in attempts:
            attempts.append(tag)
            raise FeedError('network')
        attempts.append(tag)
        title = '本期中文标题' if tag == 'toodaylab' else f'English heading for {tag}'
        return rss(title, f'https://example.com/{tag}', '中文摘要。' if tag == 'toodaylab' else f'English preview for {tag}.')

    cache = Cache(tmp_path / 'cache.json')
    opts = collector.Options(translator=Translator(engine='cache', cache=cache), pause=0)
    result = collector.run(platform_ids=('blog',), http=http, now=NOW, opts=opts, sleep=lambda _: None)
    assert attempts.count('toodaylab') == 2
    assert {i['blogger']['handle'] for i in result['items']} == set(tags)
    rows = list_pending(cache)
    assert len(rows) == 4
    assert all('interconnects' in r['src'] for r in rows[:2])
    assert all('latent-space' in r['src'] for r in rows[2:])
    assert all('full English body' not in r['src'] for r in rows)


def test_all_thirteen_feed_accounts_have_a_translated_or_native_public_item(tmp_path, monkeypatch):
    endpoint_accounts = {a['feed']: a for p, a in accounts().values() if p['id'] == 'blog' and a.get('preview_policy')}
    youtube = {a['handle']: a for p, a in accounts().values() if p['id'] == 'youtube' and a.get('preview_policy')}

    def http(url):
        if url in endpoint_accounts:
            row = endpoint_accounts[url]
            link = ('https://daringfireball.net/2026/12/independent-review' if row['preview_policy'] == 'editorials'
                    else f'https://example.com/{row["handle"]}')
            return (rss('合成中文资讯', link, '原生中文摘要。') if row['preview_policy'] == 'native_chinese'
                    else rss('Synthetic English writing', link, 'This is a synthetic summary.'))
        channel = parse_qs(urlsplit(url).query).get('channel_id', [''])[0]
        if channel in youtube:
            video = f'video{list(youtube).index(channel):06d}'
            return f'''<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015"
              xmlns:media="http://search.yahoo.com/mrss/"><entry><yt:videoId>{video}</yt:videoId>
              <title>Synthetic English writing</title><published>{NOW.isoformat()}</published>
              <media:group><media:description>This is a synthetic summary.</media:description></media:group>
              </entry></feed>'''.encode()
        raise FeedError('network')

    cache = Cache(tmp_path / 'cache.json')
    cache.put('Synthetic English writing', 'en', '合成英文内容标题', 'test')
    cache.put('This is a synthetic summary.', 'en', '这是一段合成摘要。', 'test')
    opts = collector.Options(translator=Translator(engine='cache', cache=cache), pause=0)
    opts.youtube_cache = tmp_path / 'youtube.json'
    result = collector.run(platform_ids=('blog', 'youtube'), http=http, now=NOW, opts=opts, sleep=lambda _: None)
    assert list_pending(cache) == []
    inp = tmp_path / 'in'
    inp.mkdir()
    (inp / 'bloggers.json').write_text(json.dumps(result))
    monkeypatch.setattr(import_module('rebang.archive.build'), 'DEFAULT_ARCHIVE_DIR', tmp_path / 'archive')
    out = tmp_path / 'site'
    report = builder.build(out, inp, now=NOW, hot_archive_dir=tmp_path / 'hot')
    assert len(result['items']) == 19
    assert report['posts'] == 19 and report['archive'] == 'ok'
    bloggers = json.loads((out / 'data/bloggers.json').read_text())
    assert bloggers['items'] == []
    paged_posts = (
        json.loads((out / 'data/blogger/blog/all/page-1.json').read_text())['items']
        + json.loads((out / 'data/blogger/youtube/all/page-1.json').read_text())['items']
    )
    items = {i['blogger']['handle']: i for i in paged_posts}
    assert items.keys() == {a['handle'] for a in endpoint_accounts.values()} | youtube.keys()
    assert all(row['source_name'] and row['url'] and row['body'] == '' and row['blocks'] == []
               for row in items.values())
    native_zh = {a['handle'] for a in endpoint_accounts.values() if a['preview_policy'] == 'native_chinese'}
    assert all(not items[h]['translated'] for h in native_zh)
    assert all(row['translation']['title'] == '合成英文内容标题' and row['translation']['summary'] == '这是一段合成摘要。'
               for handle, row in items.items() if handle not in native_zh)
    assert 'Synthetic English writing' not in (out / 'data/bloggers.json').read_text()
    assert 'full English body' not in (out / 'data/bloggers.json').read_text()


@pytest.mark.parametrize('headline', ['Print news', '中文标题：Print news', '中文标题：PRINT   NEWS'])
def test_mixed_english_or_prefixed_echo_is_not_public(headline):
    row = dict(title=headline, summary='', url='https://example.test/print', translated=True,
               translation={'title': '译文：Print news', 'summary': '', 'engine': 'test'})
    assert public_preview(row) is None
    row['translation']['title'] = '打印行业的新消息'
    assert public_preview(row) is not None


def test_url_only_title_is_not_public_and_translated_summary_is_bounded():
    row = dict(title='https://example.test/print', summary='', url='https://example.test/print', translated=False)
    assert public_preview(row) is None
    row.update(title='Synthetic headline', summary='An English abstract.', translated=True,
               translation={'title': '中文标题', 'summary': '这是一句合成译文。' * 50, 'engine': 'test'})
    published = public_preview(row)
    assert published is not None and len(published['translation']['summary']) == 200


def test_bad_translation_queues_one_repair_and_valid_carried_translation_survives(tmp_path):
    cache = Cache(tmp_path / 'cache.json')
    row = dict(title='Synthetic headline', summary='An English abstract.', lang='en', url='https://example.test/a')
    cache.put(row['title'], 'en', '译文：Synthetic headline', 'test')
    cache.put(row['summary'], 'en', '合成摘要。', 'test')
    translator = Translator(engine='cache', cache=cache)
    assert public_preview(translate_preview(row, 'standard', translator, cache)) is None
    [repair] = list_pending(cache)
    assert repair['src'] == row['title'] and repair['src_lang'] != 'en'
    cache.put(row['title'], repair['src_lang'], '合成标题', 'test')
    ready = translate_preview(row, 'standard', translator, cache)
    assert public_preview(ready) is not None
    assert public_preview(translate_preview(ready, 'standard')) == public_preview(ready)
    cache.put(row['title'], repair['src_lang'], 'Synthetic headline', 'test')
    assert public_preview(translate_preview(row, 'standard', translator, cache)) is None
    assert not list_pending(cache)


@pytest.mark.parametrize('open_before_write', [False, True])
def test_ordinary_request_promotes_latent_duplicate_on_disk(tmp_path, open_before_write):
    path = tmp_path / 'cache.json'
    low = Cache(path)
    first = Cache(path) if open_before_write else None
    low.want('Shared text', 'en', 'subscription-low')
    low.save()
    high = first or low
    high.want('Shared text', 'en', 'title')
    high.save()
    assert list_pending(Cache(path))[0]['kind'] == 'title'
    low.want('Shared text', 'en', 'subscription-low')
    low.save()
    assert list_pending(Cache(path))[0]['kind'] == 'title'


def test_daring_fireball_malformed_link_does_not_drop_valid_http_article():
    p, a = accounts()['daring-fireball']
    good = rss('Editorial', 'http://daringfireball.net/2026/12/editorial', 'Independent review.')
    bad = rss('Bad link', 'https://[broken', 'Broken article URL.')
    combined = bad.replace(b'</channel></rss>', good[good.index(b'<item>'):])
    assert [i['title'] for i in feed_posts(combined, p, a, NOW.isoformat())] == ['Editorial']


@pytest.mark.parametrize('platform,expected', [('blog', 23), ('youtube', 21), ('x', 66)])
def test_news_subscription_totals(platform, expected):
    assert len(next(p['accounts'] for p in load_bloggers()['platforms'] if p['id'] == platform)) == expected

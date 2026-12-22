import json
from pathlib import Path

import pytest

from rebang.archive import build as build_archive
from rebang.chinese_news import public_item, site_item
from rebang.contract import validate_items_envelope
from rebang.ingest.core import apply_translation, collect, source_table
from rebang.site import builder
from rebang.translate import Cache, Translator
from tests.rebang_site_testdata import NOW, envelope, img, news


def article(n, **overrides):
    return news('bbc-world', 'current', n, title='English headline', summary='English summary',
                body='English article body', image=img(n), lang='en', **overrides)


def translation(title='合成译文标题', summary='合成译文摘要', **fields):
    return {'title': title, 'summary': summary, 'summary_source': 'English summary',
            'engine': 'test', 'label': '机器翻译', **fields}


def read(path):
    return json.loads(path.read_text())


GATE_CASES = json.loads((Path(__file__).parent / 'fixtures/rebang/chinese-gate-cases.json').read_text(encoding='utf-8'))


@pytest.mark.parametrize('case', GATE_CASES['summaries'], ids=lambda case: case['name'])
@pytest.mark.parametrize('lang', ['zh', 'mul'])
def test_shared_chinese_gate_summaries(case, lang):
    item = dict(article(1), title='中文标题', summary=case['text'], body='', lang=lang)
    assert (public_item(item) is not None) == case['release']


@pytest.mark.parametrize('case', GATE_CASES['snapshots'], ids=lambda case: case['name'])
def test_shared_chinese_gate_legacy_snapshots(case):
    item = article(1, translated=True, translation=dict(case['translation'], engine='test', label='机器翻译'))
    assert (public_item(item) is not None) == case['release']


@pytest.mark.parametrize('sample', ['legacy-feed', 'trending', 'tweet'])
def test_incomplete_english_item_appears_only_after_full_translation(tmp_path, monkeypatch, sample):
    from tests.rebang_site_testdata import site_items

    partial = translation()
    if sample == 'legacy-feed':
        raw = article(1)
    elif sample == 'trending':
        raw = news('github-trending', 'tools', 1, title='example/plugins', lang='en',
                   summary='English summary', body='The full project description. Python · 25 stars')
    else:
        raw = dict(site_items()[-1], lang='en', image=None, summary='English summary',
                   body='The full English post includes some additional facts.')
        partial['title'] = ''  # X does not provide a separate title.
    raw.update(translated=True, translation=partial)
    native = news('cna-world', 'current', 42)
    archive = tmp_path / 'archive'
    monkeypatch.setattr(builder, '_run_archive', lambda items, out, report: build_archive(items, out, archive))
    inp, out = tmp_path / 'in', tmp_path / 'out'
    inp.mkdir()
    source = inp / 'input.json'
    full = '合成中文正文介绍了原文的详细经过和相关事实。'
    for ready in (False, True):
        if ready:
            raw['translation'] = {**partial, 'body': full}
        original = json.dumps(envelope([raw, native]))
        source.write_text(original)
        builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)
        data = out / 'data'
        expected = {native['id'], raw['id']} if ready else {native['id']}
        index = read(data / 'id-index.json')
        assert set(index) == expected
        search = {row['id']: row for row in read(data / 'search-index.json')['entries']}
        assert set(search) == expected
        if ready:
            page = read(data / index[raw['id']])
            items = page.get('items') or [item for channel in page['channels'] for item in channel['banner']]
            item = next(item for item in items if item['id'] == raw['id'])
            assert item['translation']['body'] == full
            expected_title = partial['summary'] if sample == 'tweet' else partial['title']
            assert search[raw['id']]['display_title'] == expected_title
            assert 'orig_ref' not in search[raw['id']]
            orig_ref = item['orig_ref']
            orig_file = data / 'orig' / f'{orig_ref}.json'
            assert orig_file.is_file()
            assert read(orig_file)['id'] == raw['id']
            non_orig_blob = '\n'.join(
                path.read_text(encoding='utf-8') for path in data.rglob('*.json')
                if not path.is_relative_to(data / 'orig')
            )
            assert raw['body'] not in non_orig_blob
        else:
            assert all(raw['id'] not in path.read_text() for path in data.rglob('*.json'))
        assert source.read_text() == original
        private = read(archive / '2026-11-15.json')['items']
        assert next(row['latest'] for row in private if row['id'] == raw['id']) == raw


@pytest.mark.parametrize('sample', ['blog', 'youtube', 'subscription'])
def test_blog_and_youtube_preview_cards_strip_untranslated_body_and_require_title_summary(tmp_path, monkeypatch, sample):
    from tests.rebang_site_testdata import site_items

    raw = dict(site_items()[-1], lang='en', image=None, title='English headline',
               summary='English summary', body='The full English post includes secret untranslated prose.',
               blocks=[{'type': 'p', 'text': 'Untranslated English block paragraph.'}])
    if sample == 'youtube':
        raw.update(id='youtube-UCbfYPyITQ-7l4upoX8nvctg:vid1', source_id='youtube-UCbfYPyITQ-7l4upoX8nvctg',
                   blogger=dict(raw['blogger'], platform='youtube', handle='UCbfYPyITQ-7l4upoX8nvctg'))
    else:
        handle = 'simonw' if sample == 'blog' else 'interconnects'
        raw.update(id=f'blog-{handle}:article', source_id=f'blog-{handle}',
                   blogger=dict(raw['blogger'], platform='blog', handle=handle))
        if sample == 'subscription':
            raw.update(body='', blocks=[])
    native = news('cna-world', 'current', 42)
    archive = tmp_path / 'archive'
    monkeypatch.setattr(builder, '_run_archive', lambda items, out, report: build_archive(items, out, archive))
    inp, out = tmp_path / 'in', tmp_path / 'out'
    inp.mkdir()
    source = inp / 'input.json'
    # Missing summary translation -> still blocked.
    raw.update(translated=True, translation=translation(summary=''))
    source.write_text(json.dumps(envelope([raw, native])))
    builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)
    assert set(read(out / 'data/id-index.json')) == {native['id']}
    # Title + summary translated (no tr.body) -> published as preview card with empty body & blocks.
    raw.update(translated=True, translation=translation())
    source.write_text(json.dumps(envelope([raw, native])))
    builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)
    data = out / 'data'
    assert set(read(data / 'id-index.json')) == {native['id'], raw['id']}
    assert read(data / 'bloggers.json')['items'] == []
    plat_id = raw['blogger']['platform']
    [published] = read(data / f'blogger/{plat_id}/all/page-1.json')['items']
    assert published['id'] == raw['id']
    assert published['title'] == '合成译文标题'
    assert published['summary'] == '合成译文摘要'
    assert published['body'] == ''
    assert published['blocks'] == []
    assert published['translation']['body'] == ''
    assert 'orig_ref' not in published
    assert not (data / 'orig').exists()
    assert all('secret untranslated prose' not in path.read_text()
               and 'Untranslated English block' not in path.read_text()
               for path in data.rglob('*.json'))


@pytest.mark.parametrize('case', ['localized-blog-preview', 'pasted-english-article', 'short-blog', 'long-untitled-post'])
def test_release_checks_full_source_and_real_post_translation(case):
    from rebang.bloggers.common import summary_of
    from tests.rebang_site_testdata import site_items

    if case == 'pasted-english-article':
        raw = dict(article(1), web_body_source='article',
                   body='One complete English original paragraph.\nAnother complete English original paragraph.')
        translated = translation(body='中文编者注。\n' + raw['body'])
        expected = False
    else:
        raw = dict(site_items()[-1], title='Synthetic article', lang='en',
                   body='The synthetic article has complete English prose.')
        if case == 'long-untitled-post':
            raw.update(title='', body=raw['body'] * 8)
        else:
            raw['blogger'] = dict(raw['blogger'], platform='blog')
        raw['summary'] = summary_of(raw['body'])
        translated = translation(summary='已经翻译完成的完整正文。', body='已经翻译完成的完整正文。')
        expected = case != 'localized-blog-preview'
        if not expected:
            raw.update(title='中文标题', summary='中文摘要。', lang='zh')
    if case != 'localized-blog-preview':
        raw.update(translated=True, translation=translated)
    assert (site_item(raw) is not None) is expected


def test_native_telegram_product_names_and_tags_remain_public(tmp_path, monkeypatch):
    # 电报迁入博主后与资讯频道同口径执行英文翻译红线：中文帖含英文专名/标签直接上架，纯英文未译帖拦截待译。
    items = [
        news('zaihuapd', 'tech-ai', 0, title='iPhone 17 Pro Max',
             summary='苹果发布新旗舰机型，屏幕与续航全面升级。', body='苹果发布新旗舰机型，屏幕与续航全面升级。'),
        news('zaihuapd', 'tech-ai', 1, title='Apple Vision Pro 2 发布',
             summary='Apple Vision Pro 2 发布，支持新芯片。', body='Apple Vision Pro 2 发布，支持新芯片。'),
        news('zaihuapd', 'tech-ai', 2, title='#OpenAI #GPT5 发布新能力',
             summary='#OpenAI #GPT5 今日推出推理模型更新。', body='#OpenAI #GPT5 今日推出推理模型更新。'),
        news('zaihuapd', 'tech-ai', 3, title='GitHub Copilot Workspace launches new tools',
             summary='Full untranslated English summary text.', body='Full untranslated English body text.'),
    ]
    inp, out, archive = tmp_path / 'in', tmp_path / 'out', tmp_path / 'archive'
    inp.mkdir()
    (inp / 'input.json').write_text(json.dumps(envelope(items)))
    monkeypatch.setattr(builder, '_run_archive', lambda items, dest, report: build_archive(items, dest, archive))
    builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)
    expected = {'zaihuapd:0', 'zaihuapd:1', 'zaihuapd:2'}
    assert set(read(out / 'data/id-index.json')) == expected
    assert {entry['id'] for entry in read(out / 'data/search-index.json')['entries']} == expected


def test_old_merged_reference_does_not_publish_held_item(tmp_path, monkeypatch):
    held = article(1, translated=True, translation=translation())
    native = news('tnews365', 'current', 42, merged=[{'id': held['id'], 'title_zh': '中文预览'}])
    inp, out = tmp_path / 'in', tmp_path / 'out'
    inp.mkdir()
    (inp / 'input.json').write_text(json.dumps(envelope([native, held])))
    archive = tmp_path / 'archive'
    monkeypatch.setattr(builder, '_run_archive', lambda items, dest, report: build_archive(items, dest, archive))
    builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)
    assert all(held['id'] not in path.read_text() for path in (out / 'data').rglob('*.json'))
    assert native['merged'] == [{'id': held['id'], 'title_zh': '中文预览'}]


def test_public_build_holds_untranslated_web_items_including_legacy_search(tmp_path, monkeypatch):
    archive = tmp_path / 'archive'
    legacy = article(5)
    # Seed pre-gate history directly; it must remain private and unchanged.
    archive.mkdir()
    day = archive / '2026-11-15.json'
    day.write_text(json.dumps({'date': '2026-11-15', 'items': [
        {'id': legacy['id'], 'first': legacy, 'latest': legacy}]}))
    monkeypatch.setattr(builder, '_run_archive', lambda items, out, report: build_archive(items, out, archive))
    inp, out = tmp_path / 'in', tmp_path / 'out'
    inp.mkdir()
    missing = article(1)
    echo = article(2, translated=True, translation=translation(title='English headline'))
    partial = article(3, translated=True, translation=translation(summary=''))
    ready = article(4, translated=True, translation=translation(body='合成正文写到了额外事实。\n任务已获准发射。'))
    bodyless = article(6, translated=True, translation=translation())
    english = article(7, translated=True, translation=translation(body='English article body'))
    summary_only = article(8, translated=True, translation=translation(body='合成译文摘要。'))
    rss_teaser = dict(article(9), body='English summary continued as a long teaser.', summary='English summary…',
                      translated=True, translation=translation(body='更长的摘要译文。', summary='简短预告。'))
    rss_teaser['translation']['summary_source'] = rss_teaser['summary']
    items = [missing, echo, partial, ready, bodyless, english, summary_only, rss_teaser]
    for item in items:
        # If a bad rendition gets through it can be a banner, a folded row or a search result.
        item['url'] = ready['url']
        item['web_body_source'] = 'summary' if item is rss_teaser else 'article'
    (inp / 'ingest.json').write_text(json.dumps(envelope(items)))
    builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)
    data = out / 'data'
    assert set(read(data / 'id-index.json')) == {ready['id']}
    assert {entry['id'] for entry in read(data / 'search-index.json')['entries']} == {ready['id']}
    world = next(c for c in read(data / 'meta.json')['channels'] if c['slug'] == 'current')
    assert world['total'] == 1
    published = world['banner'][0]
    assert published['body'] == ready['translation']['body']
    assert not published.get('web_body_pending')
    assert published['translation']['body'] == ready['translation']['body']
    assert not published['translation'].get('body_pending')
    assert any(r['id'] == legacy['id'] for r in read(day)['items'])


@pytest.mark.parametrize('extra,expected', [
    ({'summary': '', 'summary_source': 'stale preview', 'body': '非摘要的合格正文。'}, '非摘要的合格正文。'),
    ({'summary_source': 'stale preview', 'body': '合成译文摘要。'}, None),
    ({'blocks': [{'type': 'h', 'text': '合成译文标题'}, {'type': 'p', 'text': '合成译文摘要。'}]}, None),
    ({'body': '非摘要的合格正文。', 'blocks': 3}, '非摘要的合格正文。'),
    ({'body': '合成译文标题\nEnglish article body'}, None),
    ({'body': 'English article body\n合成译文标题'}, None),
    ({'body': '合成译文摘要。\n合成译文标题'}, None),
])
def test_article_body_gate_does_not_depend_on_summary_or_malformed_optional_blocks(extra, expected):
    item = article(1, web_body_source='article', translated=True, translation=translation() | extra)
    public = public_item(item)
    assert (public['translation']['body'] if public else None) == expected


@pytest.mark.parametrize('cached_body', ['合成译文摘要', '合格中文正文，包含更多事实。'])
def test_usable_article_body_survives_stale_summary_cache(tmp_path, cached_body):
    from rebang.ingest.core import _sha

    item = article(1, web_body_source='article', blocks=[{'type': 'p', 'text': 'English first paragraph.'},
                                                        {'type': 'p', 'text': 'English second paragraph.'}])
    wanted = '合格中文正文，包含更多事实。'
    key = _sha('\n'.join(item[field] for field in ('id', 'title', 'summary', 'body')))
    (tmp_path / 'translations.json').write_text(json.dumps({key: translation(body=cached_body,
                                                                            summary_source='old')}))
    cache = Cache(tmp_path / 'field-cache.json')
    cache.put(item['body'], 'en', wanted, 'test')
    apply_translation([item], (Translator(engine='cache', cache=cache).translate_detailed, 'cache'), tmp_path)
    public = public_item(item)
    assert public and public['translation']['body'] == wanted
    assert public['translation']['summary'] == ''


def test_linked_summary_is_not_article_body():
    preview = '任务预告，资料见 https://example.test/brief 。'
    item = article(1, web_body_source='article', translated=True, translation=translation(summary=preview, body=preview))
    assert public_item(item) is None


def test_rejected_article_cache_hit_requests_one_repair_without_changing_shared_entry(tmp_path):
    item = article(1, web_body_source='article')
    cache = Cache(tmp_path / 'field-cache.json')
    for text, zh in [(item['title'], '任务报道'), (item['summary'], '任务预告。'), (item['body'], '任务预告。')]:
        cache.put(text, 'en', zh, 'test')
    translate = (Translator(engine='cache', cache=cache).translate_detailed, 'cache')
    apply_translation([dict(item)], translate, tmp_path)
    assert [(p['src'], p['src_lang'], p['kind']) for p in cache.pending.values()] == [
        (item['body'], 'en-x-web-repair', 'body')]
    cache.put(item['body'], 'en-x-web-repair', '任务正文介绍了研究成果。', 'test')
    fresh = dict(item)
    apply_translation([fresh], translate, tmp_path)
    assert public_item(fresh)['translation']['body'] == '任务正文介绍了研究成果。'
    assert cache.get(item['body'], 'en')['zh'] == '任务预告。'
    assert not cache.pending


@pytest.mark.xfail(strict=True, raises=AssertionError, reason='A-331 已接受：中文编者注可能触发原生中文豁免')
def test_known_native_exemption_can_admit_foreign_original():
    item = dict(article(1), title='中文稿标题', summary='中文预告。', lang='mul', web_body_source='article',
                body='中文编者注。\nThe agency reported the launch.\nThe team shared the schedule.')
    assert public_item(item) is None


@pytest.mark.xfail(strict=True, raises=AssertionError, reason='A-331 已接受：跨轮次丢失过期摘要比对依据')
def test_known_stale_summary_can_be_admitted_on_following_run(tmp_path):
    from rebang.ingest.core import _sha

    item = article(1, web_body_source='article')
    key = _sha('\n'.join(item[field] for field in ('id', 'title', 'summary', 'body')))
    (tmp_path / 'translations.json').write_text(json.dumps({key: translation(summary_source='old')}))
    cache = Cache(tmp_path / 'field-cache.json')
    cache.put(item['body'], 'en', '合成译文摘要', 'test')
    translate = (Translator(engine='cache', cache=cache).translate_detailed, 'cache')
    first, second = dict(item), dict(item)
    apply_translation([first], translate, tmp_path)
    if public_item(first) is not None:
        pytest.fail('首次构建必须拒绝仍可识别的摘要')
    apply_translation([second], translate, tmp_path)
    assert public_item(second) is None


def test_original_chinese_article_with_english_quote_keeps_legacy_release():
    body = '中文正文带来关于任务的新信息。\nThe agency reported the launch.\n中文末段解释了本次发射的细节。'
    item = dict(article(1), title='中文原稿标题', summary='中文预告。', body=body, lang='mul')
    legacy = public_item(item)
    assert legacy is not None
    assert public_item(dict(item, web_body_source='article')) == legacy


def test_collected_web_article_becomes_public_when_current_cache_supplies_body(tmp_path, monkeypatch):
    archive = tmp_path / 'archive'
    monkeypatch.setattr(builder, '_run_archive', lambda items, out, report: build_archive(items, out, archive))
    source = source_table()['bbc-world'][1]['url']
    lead = 'A short preview of events.'
    body = 'The agency described its new mission and published a timetable for all planned events. ' * 8
    native_body = '中文原稿正文详细说明了本次任务的推进安排与关键时间节点，并补充了多方核验后的背景信息与公开资料。' * 5
    full_url = 'https://example.test/full'
    native_url = 'https://example.test/native'
    date = 'Sun, 15 Nov 2026 08:00:00 GMT'
    rss = ('<rss><channel>' + ''.join(
        f'<item><guid>{key}</guid><title>{title}</title><description>{summary}</description>'
        f'<link>{url}</link><pubDate>{date}</pubDate></item>'
        for key, title, summary, url in [('full', 'English headline', lead, full_url),
            ('preview', 'English teaser', lead, 'https://example.test/preview'),
            ('native', '中文原稿标题', '中文原稿摘要。', native_url)]) + '</channel></rss>').encode()
    cache, inp, out = tmp_path / 'cache', tmp_path / 'incoming', tmp_path / 'site'
    inp.mkdir()
    field_cache = Cache(tmp_path / 'field-cache.json')
    for text, zh in {'English headline': '测试新闻标题', 'English teaser': '外文预告标题', lead: '预告摘要。'}.items():
        field_cache.put(text, 'en', zh, 'test')
    translator = Translator(engine='cache', cache=field_cache)

    def http_get(url, now):
        if url == source:
            return rss
        if url == full_url:
            return f'<article><p>{body}</p></article>'.encode()
        if url == native_url:
            return f'<article><p>{native_body}</p></article>'.encode()
        raise OSError('offline fixture')

    def run(fetch):
        result = collect(NOW, fetch=fetch, db=tmp_path / 'missing.db', cache=cache,
                         http_get=http_get, inbox_loader=lambda: [],
                         translator=(translator.translate_detailed, 'cache'))
        (inp / 'ingest.json').write_text(json.dumps(result))
        builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)
        data = out / 'data'
        ids = set(read(data / 'id-index.json'))
        assert {entry['id'] for entry in read(data / 'search-index.json')['entries']} == ids
        return {item['id']: item for item in result['items']}, ids

    items, ids = run(True)
    full, preview, native = ('bbc-world:' + key for key in ('full', 'preview', 'native'))
    assert items[full]['web_body_source'] == 'article'
    assert items[preview]['web_body_source'] == 'summary'
    assert ids == {native}
    translated_body = '译文正文说明了飞行计划和日程。\n任务已获准发射。'
    field_cache.put(items[full]['body'], 'en', translated_body, 'test')
    items, ids = run(False)
    assert ids == {full, native}
    index = read(out / 'data/id-index.json')
    page_items = {row['id']: row for row in read(out / 'data' / index[full])['items']}
    assert page_items[full]['translation']['body'] == translated_body


def test_site_search_contains_only_the_current_release(tmp_path, monkeypatch):
    archive = tmp_path / 'archive'
    monkeypatch.setattr(builder, '_run_archive', lambda items, out, report: build_archive(items, out, archive))
    inp, out = tmp_path / 'in', tmp_path / 'out'
    inp.mkdir()
    removed, held, ready = [article(n) for n in (11, 12, 13)]
    translations = {'English headline': '合成标题', 'English summary': '合成摘要',
                    'English article body': '合成正文'}
    old = [dict(item) for item in (removed, held, ready)]
    apply_translation(old, (lambda batch, src: [translations.get(text) for text in batch], 'test'), tmp_path)
    feed = inp / 'ingest.json'
    feed.write_text(json.dumps(envelope(old)))
    builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)
    data = out / 'data'
    previous = read(data / 'search-index.json')
    assert {row['id'] for row in previous['entries']} == {item['id'] for item in old}

    # The same build clock must still distinguish a release with different content.
    feed.write_text(json.dumps(envelope([held, old[-1]])))
    builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)
    current = read(data / 'search-index.json')
    assert {row['id'] for row in current['entries']} == set(read(data / 'id-index.json')) == {ready['id']}
    assert current['publication_id'] == read(data / 'meta.json')['publication_id']
    assert current['publication_id'] != previous['publication_id']
    assert removed['id'] in read(archive / 'index.json')['ids']


@pytest.mark.parametrize(('target', 'page_version', 'contains_item', 'indexed'), [
    ('channel/current/page-2.json', {'publication_id': 'previous'}, True, False),
    ('channel/current/page-2.json', {'publication_id': 'current'}, True, True),
    ('channel/current/page-2.json', {}, True, False),
    ('channel/current/page-2.json', None, True, False),
    ('channel/current/page-2.json', {'publication_id': 'current'}, False, False),
    ('channel/current/merged.json', {'publication_id': 'previous'}, True, False),
    ('channel/current/merged.json', {'publication_id': 'current'}, True, True),
    ('channel/world/page-2.json', {'publication_id': 'current'}, True, False),
    ('channel/world/merged.json', {'publication_id': 'current'}, True, False),
    ('blogger/x/all/page-2.json', {'built_at': 'old', 'blogger_revision': 'rev'}, True, False),
    ('blogger/x/all/page-2.json', {'built_at': 'now', 'blogger_revision': 'rev'}, True, True),
    ('bloggers.json', {'built_at': 'now', 'blogger_revision': 'old'}, True, False),
    ('bloggers.json', {'built_at': 'now', 'blogger_revision': 'rev'}, True, True),
])
def test_archive_search_checks_public_page_version(tmp_path, target, page_version, contains_item, indexed):
    item = article(1)
    translations = {'English headline': '合成标题', 'English summary': '合成摘要',
                    'English article body': '完整中文正文另有具体事实。'}
    apply_translation([item], (lambda batch, src: [translations.get(text) for text in batch], 'test'), tmp_path)
    published = site_item(item)
    assert published is not None

    out = tmp_path / 'out'
    data = out / 'data'
    (data / target).parent.mkdir(parents=True)
    meta = {'publication_id': 'current', 'built_at': 'now', 'blogger_revision': 'rev'}
    (data / 'meta.json').write_text(json.dumps(meta))
    (data / 'id-index.json').write_text(json.dumps({item['id']: target}))
    if page_version is not None:
        (data / target).write_text(json.dumps({**page_version, 'items': [published] if contains_item else []}))

    build_archive([item], out, archive_dir=tmp_path / 'archive', generated_at=NOW)

    search = read(data / 'search-index.json')
    assert search['publication_id'] == 'current'
    assert [entry['id'] for entry in search['entries']] == ([item['id']] if indexed else [])


@pytest.mark.parametrize(('channels', 'id_index', 'indexed'), [
    (None, {'bbc-world:2': 'meta.json'}, False),
    ([{'banner': None}, None, {'banner': [{'title': '缺编号的合成标题'}]}], {'bbc-world:2': 'meta.json'}, False),
    ([{'banner': [None, {'title': '缺编号的合成标题'}, {'id': 'bbc-world:2'}]}], {'bbc-world:2': 'meta.json'}, False),
    ([{'banner': [None, {'title': '缺编号的合成标题'}, 'PUBLISHED']}], {'bbc-world:2': 'meta.json'}, True),
    ([{'banner': ['PUBLISHED']}], ['bbc-world:2'], False),
])
def test_archive_search_skips_malformed_banner_inputs(tmp_path, channels, id_index, indexed):
    item = article(2, translated=True, translation=translation(body='完整中文正文另有具体事实。'))
    published = site_item(item)
    assert published is not None
    resolved_channels = [
        ({**ch, 'banner': [published if row == 'PUBLISHED' else row for row in ch['banner']]}
         if isinstance(ch, dict) and isinstance(ch.get('banner'), list) else ch)
        for ch in channels
    ] if isinstance(channels, list) else channels
    out = tmp_path / 'out'
    data = out / 'data'
    data.mkdir(parents=True)
    (data / 'meta.json').write_text(json.dumps({'publication_id': 'current', 'channels': resolved_channels}))
    (data / 'id-index.json').write_text(json.dumps(id_index))

    build_archive([item], out, archive_dir=tmp_path / 'archive', generated_at=NOW)

    search = read(data / 'search-index.json')
    assert search['publication_id'] == 'current'
    assert [entry['id'] for entry in search['entries']] == ([item['id']] if indexed else [])


def test_mixed_web_items_survive_ingest_contract_and_publish_with_chinese_previews(tmp_path, monkeypatch):
    repo = news('github-trending', 'tools', 1, lang='zh', title='example/project',
                summary='这是中文项目简介。', body='This repository has an English readme.')
    native_repo = news('github-trending', 'tools', 2, lang='zh', title='example/other',
                       summary='另一个中文项目。', body='')
    mixed = dict(article(3), lang='zh-Hant', title='中文新聞標題', summary='中文新聞摘要。',
                 body='This report is written in English.',
                 blocks=[{'type': 'p', 'text': 'This report is written in English.'}])
    mixed_summary = dict(article(4), lang='zh', title='中文标题配外文摘要',
                         summary='English report on the Chinese market 中国市场', body='中文正文已经就绪。')
    english = dict(article(5), source_id='mit-news-ai', channel='tech-ai', id='mit-news-ai:5',
                   summary='已有中文摘要。')
    held = dict(article(6), lang='zh', title='本条摘要尚未就绪', summary='This preview is not translated.', body='')
    items = [repo, native_repo, mixed, mixed_summary, english, held]
    texts = {repo['body']: '这是项目的中文全文。', mixed['body']: '这是报道的中文全文。',
             mixed_summary['summary']: '关于中国市场的报道。', english['title']: '科技新闻的中文标题',
             english['body']: '这是科技新闻的中文全文。'}
    calls = []

    def fake(batch, src):
        calls.extend(batch)
        return [texts.get(text) for text in batch]

    assert apply_translation(items, None) == 0
    assert all(item['lang'] == 'mul' for item in (repo, mixed, mixed_summary, held))
    for item in (repo, mixed):
        assert public_item(item)['translated'] is False
    assert public_item(mixed_summary) is None

    apply_translation(items, (fake, 'test'), tmp_path)
    assert validate_items_envelope(envelope(items)) == []
    assert set(calls) == set(texts) | {held['summary']}
    assert not native_repo['translated']
    assert not held['translated']
    assert repo['translation']['body'] == texts[repo['body']]
    assert mixed['translation']['blocks'][0]['text'] == texts[mixed['body']]
    assert not mixed_summary['translation'].get('body_pending')

    cached = [dict(item, translated=False, translation=None) for item in items]
    calls.clear()
    apply_translation(cached, (fake, 'test'), tmp_path)
    assert set(calls) == {held['summary']}
    assert validate_items_envelope(envelope(cached)) == []
    assert [item.get('translation') for item in cached] == [item.get('translation') for item in items]

    inp, out = tmp_path / 'in', tmp_path / 'out'
    inp.mkdir()
    (inp / 'ingest.json').write_text(json.dumps(envelope(items)))
    monkeypatch.setattr(builder, '_run_archive', lambda items, out, report: build_archive(items, out, tmp_path / 'archive'))
    monkeypatch.setenv('REBANG_TRANSLATE_CACHE', str(tmp_path / 'field-cache.json'))
    builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)
    data = out / 'data'
    assert set(read(data / 'id-index.json')) == {item['id'] for item in items if item is not held}
    channels = {c['slug']: c for c in read(data / 'meta.json')['channels']}
    assert channels['current']['total'] == 2
    assert channels['tools']['total'] == 2
    assert channels['tech-ai']['total'] == 1
    results = {row['id']: row for row in read(data / 'search-index.json')['entries']}
    assert results[repo['id']]['display_title'] == f'{repo["title"]} · {repo["summary"]}'
    assert results[repo['id']]['display_summary'] == repo['summary']
    assert results[mixed['id']]['display_title'] == mixed['title']
    assert results[mixed_summary['id']]['display_summary'] == texts[mixed_summary['summary']]
    assert results[english['id']]['display_summary'] == english['summary']


def test_archive_only_uses_current_safe_rendition_for_same_id(tmp_path):
    archive, out = tmp_path / 'archive', tmp_path / 'out'
    good = article(1, translated=True, translation=translation(body='完整中文正文另有具体事实。'))
    build_archive([good], out, archive)
    assert len(read(out / 'data/search-index.json')['entries']) == 1
    build_archive([article(1)], out, archive)
    assert read(out / 'data/search-index.json')['entries'] == []


def test_archived_only_item_does_not_publish_from_cache_or_rewrite_history(tmp_path, monkeypatch):
    from rebang.translate import Cache

    filename = tmp_path / 'translation/cache.json'
    monkeypatch.setenv('REBANG_TRANSLATE_CACHE', str(filename))
    archive, out = tmp_path / 'archive', tmp_path / 'out'
    raw = article(1, translated=True, translation=translation(title='', summary='', body_pending=True))
    build_archive([raw], out, archive)
    day = archive / '2026-11-15.json'
    original = day.read_bytes()
    assert read(out / 'data/search-index.json')['entries'] == []
    cache = Cache(filename)
    cache.put(raw['title'], 'en', '补回的中文标题', 'test')
    cache.put(raw['summary'] + ' changed', 'en', '不能用于旧稿的译文', 'test')
    cache.save()
    build_archive([], out, archive)
    assert read(out / 'data/search-index.json')['entries'] == []
    cache.put(raw['summary'], 'en', '补回的中文摘要', 'test')
    cache.save()
    build_archive([], out, archive)
    assert read(out / 'data/search-index.json')['entries'] == []
    cache.put(raw['body'], 'en', '补回的中文正文，讲述更多事实。', 'test')
    cache.save()
    build_archive([], out, archive)
    assert read(out / 'data/search-index.json')['entries'] == []
    assert day.read_bytes() == original


def test_ingest_retries_a_sticky_partial_render_when_summary_becomes_available(tmp_path):
    texts = {'English headline': '合成译文标题'}

    def fake(batch, src):
        return [texts.get(t) for t in batch]

    first, second = article(1), article(1)
    apply_translation([first], (fake, 'test'), tmp_path)
    assert first['translation']['summary'] == ''
    texts['English summary'] = '合成译文摘要'
    apply_translation([second], (fake, 'test'), tmp_path)
    assert second['translation']['summary'] == '合成译文摘要'


def test_mixed_language_website_uses_original_only_when_default_fields_are_chinese():
    from rebang.chinese_news import public_item

    original = dict(article(1), lang='zh', title='这是一条中文新闻', summary='', body='https://example.com')
    assert public_item(original)['web_body_pending'] is True
    assert public_item(dict(original, summary='A preview still written in English')) is None
    assert public_item(dict(original, body='中文导语。\nAn untranslated whole paragraph.'))['translated'] is False
    candidate = dict(article(1), translated=True,
                     translation=translation(body='这是中文全文。', blocks=[{'type': 'p', 'text': 'English body'}]))
    safe = public_item(candidate)
    assert safe['web_body_pending'] is True
    assert 'body' not in safe['translation']
    assert 'blocks' not in safe['translation']
    assert 'blocks' in candidate['translation']
    pre = [{'type': 'p', 'text': '下面是安装命令。'}, {'type': 'pre', 'text': 'npm install example'}]
    chinese_with_code = dict(original, blocks=pre, body='下面是安装命令。\n\nnpm install example')
    safe_code = public_item(chinese_with_code)
    assert safe_code['title'] == chinese_with_code['title']
    assert not safe_code['translated']
    assert safe_code['blocks'] == []
    for echo in ('OpenAI launches new model in 中国人工智能市场', 'OpenAI Launches New Model In 中国人工智能市场'):
        assert public_item(dict(candidate, summary=echo, translation=translation(summary=echo, summary_source=echo))) is None
        assert public_item(dict(candidate, body=echo, translation=translation(body=echo)))['translation']['body_pending']
    stale = translation(summary='第一段。第二段。')
    stale.pop('summary_source')
    assert public_item(dict(candidate, summary='First paragraph.', translation=stale)) is None


def test_github_repository_identifier_with_usable_chinese_preview_needs_no_translation():
    from rebang.chinese_news import public_item

    repo = news('github-trending', 'tools', 7, lang='zh', title='example/project',
                summary='这是中文项目简介。', body='这是中文正文。')
    assert public_item(repo)['web_body_pending'] is True
    assert public_item(dict(repo, summary='An English project summary')) is None


def test_translated_fulltext_does_not_replace_translation_of_shorter_summary(tmp_path):
    from rebang.chinese_news import public_item

    raw = dict(article(1), summary='First paragraph.', body='First paragraph.\nSecond paragraph.')
    translated = {'English headline': '合成译文标题', raw['body']: '第一段。第二段。'}
    apply_translation([raw], (lambda batch, src: [translated.get(t) for t in batch], 'test'), tmp_path)
    assert raw['translation']['body'] == '第一段。第二段。'
    assert raw['translation']['summary'] == ''
    assert public_item(raw) is None


def test_bad_shared_cache_requeues_web_field_once_without_overwriting_other_consumers(tmp_path):
    from rebang.translate import Cache, Translator, list_pending

    filename = tmp_path / 'cache.json'
    cache = Cache(filename)
    cache.put('English summary', 'en', 'English summary', 'test')
    cache.save()
    translator = Translator('cache', cache=Cache(filename))
    assert translator.translate_detailed(['English summary'], 'en', ['web:summary']) is None
    translator.save()
    cache = Cache(filename)
    (row,) = list_pending(cache)
    assert row['kind'] == 'summary'
    assert row['src_lang'] != 'en'
    cache.put(row['src'], row['src_lang'], '合成中文摘要。', 'test')
    cache.save()
    translator = Translator('cache', cache=Cache(filename))
    assert translator.translate_detailed(['English summary'], 'en', ['web:summary'])[0] == ['合成中文摘要。']
    assert translator.translate_detailed(['English summary'], 'en', ['summary'])[0] == ['English summary']
    assert list_pending(translator.cache) == []

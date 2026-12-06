import json
from importlib import import_module
from xml.etree import ElementTree

import pytest

from rebang.bloggers.common import summary_of
from rebang.site import builder
from tests.rebang_site_testdata import NOW, envelope, hotsearch, news, site_items


def post(n, **fields):
    return dict(site_items()[-1], id=f'x-simonw:{n}', title='合成标题', summary='合成摘要',
                body='合成正文，介绍了几个重要细节。') | fields


def translated(**fields):
    return {'title': '译文标题', 'summary': '完整中文摘要', 'body': '完整中文正文介绍了额外事实。',
            'label': '机器翻译', 'engine': 'synthetic'} | fields


@pytest.fixture
def publish(tmp_path, monkeypatch):
    archive = import_module('rebang.archive.build')
    monkeypatch.setattr(archive, 'DEFAULT_ARCHIVE_DIR', tmp_path / 'private')
    inputs, output = tmp_path / 'in', tmp_path / 'out'
    inputs.mkdir()

    def run(*items, hot=None):
        original = json.dumps(envelope(items), ensure_ascii=False)
        path = inputs / 'items.json'
        path.write_text(original, encoding='utf-8')
        if hot is not None:
            (inputs / 'hot.json').write_text(json.dumps(hot), encoding='utf-8')
        builder.build(output, inputs, now=NOW, web_dir=None, hot_archive_dir=None,
                      public_base='https://news.example.test/')
        assert path.read_text(encoding='utf-8') == original
        return output

    return run


def index(output):
    return json.loads((output / 'data/id-index.json').read_text())


def public_text(output):
    return '\n'.join(p.read_text(encoding='utf-8') for p in output.rglob('*')
                     if p.suffix in {'.json', '.xml'} and p.is_file())


def test_mixed_original_cannot_displace_a_translated_post_at_same_url(publish):
    ready = post(2, title='Synthetic headline', summary='Short original', body='The original contains additional facts.',
                 lang='en', translated=True, translation=translated())
    mixed = post(1, title='Subscribe!', summary='中文说明。Please Review The Previous Draft.',
                 blocks=[{'type': 'p', 'text': '中文说明。Keep this sentence in English.'}])
    output = publish(mixed, ready)
    assert set(index(output)) == {ready['id']}
    assert 'Short original' not in public_text(output)
    assert 'The original contains additional facts' not in public_text(output)


def test_book_title_punctuation_does_not_exempt_english_or_nested_discussion(publish):
    marker = 'Please Review The Previous Draft'
    body = marker + ' before release.'
    mixed = post(1, body=body, lang='en', translated=True,
                 translation=translated(summary=f'请阅读《{marker}》后再修改。'))
    ready = post(2, url='https://example.test/ready')
    ready['blogger'] = {**ready['blogger'],
                        'quote': {'handle': 'test', 'text': f'补充说明《{marker}》。'},
                        'comments': [{'handle': 'test', 'text': f'补充说明《{marker}》。'}]}
    output = publish(mixed, ready)
    assert {ready['id']} <= set(index(output))
    assert marker not in public_text(output)


def test_native_preview_is_not_blocked_by_unavailable_body(publish):
    native = post(1, body='正文待译', web_body_pending=True)
    native['blogger'] = {**native['blogger'], 'comments': None}
    output = publish(native)
    assert set(index(output)) == {native['id']}
    assert '正文待译' not in public_text(output)


def test_partial_body_translation_cannot_ship_short_english_original(publish):
    mixed = post(1, body='A synthetic source with some facts. Try again.', lang='en', translated=True,
                 translation=translated(body='合成正文介绍了原文事实。Try again.'))
    output = publish(mixed)
    assert mixed['id'] not in index(output)
    assert 'Try again' not in public_text(output)


def test_native_untitled_post_keeps_its_card_shape_and_has_a_feed_title(publish):
    native = post(1, title='')
    output = publish(native)
    [item] = json.loads((output / 'data/bloggers.json').read_text())['items']
    assert item['id'] == native['id']
    assert item['title'] == ''
    assert item['summary'] == native['summary']
    rss = ElementTree.parse(output / 'rss.xml')
    assert rss.findtext('./channel/item/title') == native['summary']


def test_exports_share_public_catalog(publish):
    ready = post(1)
    pending = post(2, url='https://example.test/pending', body='The whole body is still in English.', lang='en')
    output = publish(ready, pending)
    ids = set(index(output))
    search = json.loads((output / 'data/search-index.json').read_text())
    rss = ElementTree.parse(output / 'rss.xml')
    urls = ElementTree.parse(output / 'sitemap.xml').findall('.//{*}loc')
    detail = f'https://news.example.test/#/item/{ready["id"]}'
    assert ids == {ready['id']} == {entry['id'] for entry in search['entries']}
    assert rss.findall('./channel/item/link')[0].text == detail
    assert [node.text for node in urls] == ['https://news.example.test/']


def test_a_hotsearch_export_cannot_bypass_the_chinese_gate(publish):
    hot = hotsearch()
    hot['providers'][0]['items'].append({'rank': 14, 'title': 'Keep the original in English',
                                         'url': 'https://example.test/no-translation'})
    output = publish(hot=hot)
    assert '合成置顶' in public_text(output)
    assert 'Keep the original in English' not in public_text(output)


def test_distinct_source_titles_do_not_fold_when_their_translations_match(publish):
    url = 'https://example.test/shared'
    a = news('bbc-world', 'current', 1, title='First synthetic headline', lang='en', url=url,
             body='First article comes with extra details.', translated=True, translation=translated())
    b = news('guardian-world', 'current', 2, title='Second synthetic headline', lang='en', url=url,
             body='Second article comes with extra details.', translated=True, translation=translated())
    output = publish(a, b)
    assert set(index(output)) == {a['id'], b['id']}
    assert not (output / 'data/channel/current/merged.json').exists()


def test_bracketed_english_cannot_win_url_dedup_and_product_name_is_kept(publish):
    held_title = '发布说明（Stop!）'
    native_title = '苹果为 Apple Watch 推出新功能'
    held = post(1, title=held_title)
    ready = post(2, title='Synthetic headline', body='The original reports several facts.',
                 lang='en', translated=True, translation=translated())
    native = news('tnews365', 'current', 3, title=native_title, body='合成完整正文。', web_body_pending=True)
    hot = hotsearch()
    hot['providers'][0]['items'] += [dict(rank=rank, title=title, url=f'https://example.test/{rank}')
                                    for rank, title in [(14, held_title), (15, native_title)]]
    output = publish(held, ready, native, hot=hot)
    assert set(index(output)) == {native['id'], ready['id']}
    public = public_text(output)
    assert held_title not in public
    assert native_title in (output / 'data/hotsearch.json').read_text()


@pytest.mark.parametrize('fields', [
    {'body': '', 'summary': '', 'blocks': [{'type': 'p', 'text': '段落中文内容。'}]},
    {'body': '这个消息的中文正文。', 'summary': 'https://example.test/only-url'},
    {'body': '', 'summary': '', 'blogger': {**post(1)['blogger'], 'quote': {'handle': 'example', 'text': '中文引用内容。'}}},
])
def test_native_untitled_post_can_use_other_public_chinese_text(publish, fields):
    item = post(1, title='', **fields)
    output = publish(item)
    assert set(index(output)) == {item['id']}
    title = ElementTree.parse(output / 'rss.xml').findtext('./channel/item/title')
    assert title and '中文' in title


@pytest.mark.parametrize(('lang', 'body'), [('mul', ''), ('en', '正文待译'), ('en', '2026')])
def test_translated_news_teaser_is_not_a_complete_article(publish, lang, body):
    item = news('bbc-world', 'current', 1, title='English headline', summary='English summary', body=body,
                lang=lang, translated=True, translation=translated(summary_source='English summary'),
                web_body_source='summary')
    assert not index(publish(item))


def test_translated_post_title_cannot_turn_pending_native_summary_into_preview(publish):
    item = post(1, title='English headline', body='', lang='mul', translated=True,
                translation=translated(), web_body_pending=True)
    assert not index(publish(item))


def test_long_post_with_title_only_body_is_not_complete(publish):
    source = 'The original reports several different facts and observations. ' * 10
    item = post(1, title='English headline', summary=summary_of(source), body=source, lang='en',
                translated=True, translation=translated(body='译文标题'))
    assert not index(publish(item))


@pytest.mark.parametrize('blocks', [None, [{'type': 'p', 'text': '第一段中译。'}],
                                    [None, {'type': 'p', 'text': '第一段中译。'}]])
def test_partial_or_bad_translation_layout_does_not_replace_full_body(publish, blocks):
    item = post(1, title='English headline', body='The first paragraph.\nThe second paragraph.', lang='en',
                translated=True, translation=translated(body='第一段中译。\n第二段也译完了。', blocks=blocks))
    output = publish(item)
    [entry] = json.loads((output / 'data/bloggers.json').read_text())['items']
    assert entry['body'].endswith('第二段也译完了。')
    assert entry['blocks'] == []


@pytest.mark.parametrize('changed', [False, True])
def test_same_id_older_translation_only_applies_to_unchanged_source(publish, changed):
    old = post(1, title='English headline', body='The original reports a fact.', lang='en', translated=True,
               translation=translated(), fetched_at='2026-11-15T18:00:00+08:00')
    new = {**old, 'translated': False, 'fetched_at': '2026-11-15T18:10:00+08:00'}
    new.pop('translation')
    if changed:
        new['body'] += ' An additional fact needs translating.'
    assert set(index(publish(old, new))) == (set() if changed else {old['id']})


def test_nested_metadata_does_not_export_editorial_original(publish):
    marker = 'Untranslated original news'
    item = post(1)
    item['blogger'] = {**item['blogger'], 'media': [{'type': 'image', 'url': 'https://example.test/img', 'alt': marker}]}
    hot = hotsearch()
    hot['providers'][0]['original_items'] = [{'title': marker}]
    assert marker not in public_text(publish(item, hot=hot))


def test_standalone_search_does_not_reexport_legacy_english_details(tmp_path):
    out = tmp_path / 'out'
    data = out / 'data'
    page = 'channel/current/page-1.json'
    (data / page).parent.mkdir(parents=True)
    native = news('tnews365', 'current', 1)
    old = news('bbc-world', 'current', 2, title='Original article headline', summary='Original article summary.',
               body='The complete original body with extra facts.', lang='en', translated=True,
               translation=translated(summary_source='Original article summary.'))
    (data / 'meta.json').write_text(json.dumps({'publication_id': 'old'}))
    (data / 'id-index.json').write_text(json.dumps({item['id']: page for item in [native, old]}))
    (data / page).write_text(json.dumps({'publication_id': 'old', 'items': [native, old]}))
    import_module('rebang.archive.build').build([], out, archive_dir=tmp_path / 'private')
    index_data = (data / 'search-index.json').read_text()
    assert old['id'] in index_data and native['id'] in index_data
    assert 'Original article' not in index_data


def test_rss_can_be_parsed_when_an_item_has_an_xml_invalid_character(publish):
    output = publish(post(1, title='合成\v标题'))
    assert ElementTree.parse(output / 'rss.xml').findtext('./channel/item/title') == '合成 标题'


@pytest.mark.parametrize('base', ['https://bad host.invalid/path', 'https://example.test:bad', 'https://:443/path'])
def test_sitemap_rejects_malformed_base(tmp_path, base):
    with pytest.raises(ValueError, match='public_base'):
        builder._write_exports(tmp_path, [], base)
    assert not list(tmp_path.iterdir())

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


def public_text(output, *, include_orig=False):
    orig_dir = output / 'data' / 'orig'
    return '\n'.join(
        p.read_text(encoding='utf-8') for p in output.rglob('*')
        if p.suffix in {'.json', '.xml'} and p.is_file()
        and (include_orig or not p.is_relative_to(orig_dir))
    )


def blogger_items(output):
    assert json.loads((output / 'data/bloggers.json').read_text(encoding='utf-8'))['items'] == []
    rows = []
    for p in sorted((output / 'data/blogger').glob('*/all/page-*.json')):
        if p.parent.parent.name == 'rhythm-read':
            continue
        rows.extend(json.loads(p.read_text(encoding='utf-8'))['items'])
    return rows


def test_mixed_original_cannot_displace_a_translated_post_at_same_url(publish):
    ready = post(2, title='Synthetic headline', summary='Short original', body='The original contains additional facts.',
                 lang='en', translated=True, translation=translated())
    mixed = post(1, title='Subscribe!', summary='中文说明。Please Review The Previous Draft.',
                 blocks=[{'type': 'p', 'text': '中文说明。Keep this sentence in English.'}])
    output = publish(mixed, ready)
    assert set(index(output)) == {ready['id']}
    assert 'Short original' not in public_text(output)
    assert 'The original contains additional facts' not in public_text(output)
    assert 'Please Review The Previous Draft' not in public_text(output, include_orig=True)
    assert 'Keep this sentence in English' not in public_text(output, include_orig=True)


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
    assert f'《{marker}》' not in public_text(output, include_orig=True)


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
    [item] = blogger_items(output)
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
    held = post(1, title='Synthetic headline', body='The original reports several facts.',
                lang='en', translated=True, translation=translated(title=held_title))
    ready = post(2, title='Synthetic headline', body='The original reports several facts.',
                 lang='en', translated=True, translation=translated())
    native = news('tnews365', 'current', 3, title=native_title, body='合成完整正文。', web_body_pending=True)
    hot = hotsearch()
    hot['providers'][0]['items'].append(dict(rank=15, title=native_title, url='https://example.test/15'))
    output = publish(held, ready, native, hot=hot)
    assert set(index(output)) == {native['id'], ready['id']}
    public = public_text(output)
    assert held_title not in public
    assert native_title in (output / 'data/hotsearch.json').read_text()


def test_native_chinese_news_defaults_are_all_published(publish):
    cases = [
        news('tnews365', 'current', 101, title='Claude Code 发布新版本'),
        news('tnews365', 'current', 102, title='iPhone 17 Pro Max 首发评测'),
        news('tnews365', 'current', 103, title='Node.js 24 发布'),
        news('tnews365', 'current', 104, title='美国 U.S. 经济数据'),
        news('tnews365', 'current', 105, title='苹果发布 Vision Pro 2'),
        news('tnews365', 'current', 106, title='特斯拉 Model Y 降价'),
        news('tnews365', 'current', 107, title='GitHub Copilot 新功能'),
        news('tnews365', 'current', 108, body='合成正文说明。\n频道：@tnews365'),
        news('tnews365', 'current', 109, body='合成正文说明。\nvia Reuters'),
        news('tnews365', 'current', 110, body='合成正文说明。\n来源：The Verge'),
        news('tnews365', 'current', 111, body='合成正文说明。\n#Apple #iPhone'),
        news('tnews365', 'current', 112, body='新版 VS Code 支持 Copilot Chat。'),
        news('tnews365', 'current', 113, body='他说："This is great."'),
        news('tnews365', 'current', 114, title='Node.js 24 安装指南',
             body='安装命令如下。\nnpm install next',
             blocks=[{'type': 'p', 'text': '安装命令如下。'},
                     {'type': 'pre', 'text': 'npm install next && node server.js'}]),
    ]
    output = publish(*cases)
    expected = {item['id'] for item in cases}
    search = json.loads((output / 'data/search-index.json').read_text())
    assert set(index(output)) == expected
    assert {entry['id'] for entry in search['entries']} == expected


def test_native_chinese_blogger_posts_with_products_quotes_and_code_remain_public(publish):
    product_post = post(10, url='https://example.test/post-10', title='',
                        summary='今天试用了 Claude Code，感觉不错。', body='今天试用了 Claude Code，感觉不错。')
    code_post = post(11, url='https://example.test/post-11', title='Node.js 24 实践笔记',
                     summary='新版 VS Code 支持 Copilot Chat。',
                     body='新版 VS Code 支持 Copilot Chat。\n他说："This is great."',
                     blocks=[{'type': 'p', 'text': '新版 VS Code 支持 Copilot Chat。'},
                             {'type': 'pre', 'text': 'const server = createServer((req, res) => res.end("ok"));'}])
    discussed = post(12, url='https://example.test/post-12', title='Claude Code 体验总结',
                     summary='分享使用体会。', body='分享使用体会。')
    discussed['blogger'] = {
        **discussed['blogger'],
        'quote': {'handle': 'peer', 'text': '今天试用了 Claude Code，感觉不错。'},
        'comments': [
            {'handle': 'cn', 'text': '新版 VS Code 支持 Copilot Chat。'},
            {'handle': 'en', 'text': 'This entire English comment should still be stripped.'},
        ],
    }
    output = publish(product_post, code_post, discussed)
    assert set(index(output)) == {product_post['id'], code_post['id'], discussed['id']}
    bloggers = {row['id']: row for row in blogger_items(output)}
    assert bloggers[discussed['id']]['blogger']['quote']['text'] == '今天试用了 Claude Code，感觉不错。'
    assert [c['text'] for c in bloggers[discussed['id']]['blogger']['comments']] == ['新版 VS Code 支持 Copilot Chat。']
    assert 'should still be stripped' not in public_text(output)


def test_native_chinese_hotsearch_defaults_remain_public_while_english_prose_is_held(publish):
    defaults = ['iPhone 17 Pro Max 首发', 'Claude Code 爆火', 'BLACKPINK', 'T1 vs BLG']
    hot = hotsearch()
    for offset, title in enumerate(defaults, start=14):
        hot['providers'][0]['items'].append({'rank': offset, 'title': title, 'url': f'https://example.test/hot/{offset}'})
    hot['providers'][0]['items'].append({'rank': 20, 'title': 'Keep the original in English',
                                         'url': 'https://example.test/hot/en'})
    output = publish(hot=hot)
    rendered = json.loads((output / 'data/hotsearch.json').read_text())
    titles = {item['title'] for item in rendered['providers'][0]['items']}
    assert set(defaults) <= titles
    assert 'Keep the original in English' not in titles


def test_foreign_untranslated_and_partial_translations_remain_blocked(publish):
    blocked = [
        news('bbc-world', 'current', 201, title='English headline', summary='English summary',
             body='Full English article body.', lang='en'),
        news('tnews365', 'current', 202, title='English TG headline', summary='English TG summary',
             body='Full English TG body.', lang='en'),
        post(203, url='https://example.test/b203', title='English post', summary='English summary',
             body='Full English post body.', lang='en'),
        post(204, url='https://example.test/b204', title='', summary='English summary without Chinese.',
             body='', lang='zh'),
        post(205, url='https://example.test/b205', title='English headline', summary='English summary',
             body='This article has two English sentences.', lang='en', translated=True,
             translation=translated(body='第一句译文。This sentence stayed in English.')),
    ]
    output = publish(*blocked)
    assert index(output) == {}


def test_published_subscription_preview_has_no_public_body(publish):
    from rebang.bloggers.subscriptions import translate_preview

    raw = post(301, id='blog-toodaylab:301', source_id='blog-toodaylab',
               url='https://www.toodaylab.com/posts/301', title='理想生活实验室合成标题',
               summary='原生中文预览摘要。', body='不应公开的原始正文段落。',
               blocks=[{'type': 'p', 'text': '不应公开的正文块。'}])
    raw['blogger'] = {**raw['blogger'], 'platform': 'blog', 'handle': 'toodaylab'}
    preview = translate_preview(raw, 'native_chinese')
    output = publish(preview)
    [published] = blogger_items(output)
    assert published['id'] == raw['id']
    assert published['body'] == ''
    assert published['blocks'] == []
    assert '不应公开' not in public_text(output)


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
    [entry] = blogger_items(output)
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


def test_und_quote_and_media_only_posts_remain_public_without_leaking_english(publish):
    und_quote = post(401, url='https://example.test/x/401', lang='und', title='', summary='', body='', image=None)
    und_quote['blogger'] = {**und_quote['blogger'], 'media': [],
                            'quote': {'handle': 'peer', 'text': '转发一条中文引用内容，含 Claude Code 说明。'}}

    und_media = post(402, url='https://example.test/x/402', lang='und', title='', summary='', body='',
                     image={'url': 'https://img.test/x402.png', 'alt': 'Untranslated English alt text'})
    und_media['blogger'] = {
        **und_media['blogger'],
        'media': [{'type': 'image', 'url': 'https://img.test/x402.png', 'alt': 'Untranslated English media alt'}],
        'quote': {'handle': 'en', 'text': 'This untranslated English quote must be stripped.'},
    }

    zh_media = post(403, id='weibo-u1:403', source_id='weibo-u1', url='https://weibo.com/u1/403',
                    lang='zh', title='', summary='', body='', image={'url': 'https://img.test/wb403.png'})
    zh_media['blogger'] = {'platform': 'weibo', 'handle': 'u1', 'display_name': '微博博主',
                           'media': [{'type': 'image', 'url': 'https://img.test/wb403.png'}], 'quote': None}

    und_en_quote = post(404, url='https://example.test/x/404', lang='und', title='', summary='', body='', image=None)
    und_en_quote['blogger'] = {**und_en_quote['blogger'], 'media': [],
                               'quote': {'handle': 'en', 'text': 'Only an untranslated English quote here.'}}

    output = publish(und_quote, und_media, zh_media, und_en_quote)
    assert set(index(output)) == {und_quote['id'], und_media['id'], zh_media['id']}
    bloggers = {row['id']: row for row in blogger_items(output)}
    assert bloggers[und_quote['id']]['title'] == ''
    assert bloggers[und_quote['id']]['blogger']['quote']['text'] == '转发一条中文引用内容，含 Claude Code 说明。'
    assert bloggers[und_media['id']]['title'] == ''
    assert bloggers[und_media['id']]['blogger']['quote'] is None
    assert 'alt' not in bloggers[und_media['id']]['image']
    assert bloggers[zh_media['id']]['title'] == ''
    assert ElementTree.parse(output / 'rss.xml').getroot().tag == 'rss'
    exported = public_text(output)
    assert 'Untranslated English' not in exported
    assert 'untranslated English quote' not in exported


def test_foreign_blog_and_youtube_preview_cards_strip_english_body_and_blocks(publish):
    blog_post = post(
        501, id='blog-karpathy:501', source_id='blog-karpathy',
        url='https://karpathy.bearblog.dev/post-501/',
        lang='en', title='Building Claude Code Workflows',
        summary='A long technical essay about Claude Code and OpenAI API.',
        body='SECRET_BLOG_BODY_LEAK_MARKER This is a very long untranslated English blog article body. ' * 20,
        blocks=[{'type': 'p', 'text': 'SECRET_BLOG_BLOCK_LEAK_MARKER Untranslated English paragraph block.'}],
        translated=True,
        translation={'title': '使用 Claude Code 搭建工作流', 'summary': '分享使用 Claude Code 与 OpenAI API 的实践心得。',
                     'engine': 'synthetic', 'label': '机器翻译'},
    )
    blog_post['blogger'] = {**blog_post['blogger'], 'platform': 'blog', 'handle': 'karpathy', 'display_name': 'Andrej Karpathy'}

    yt_post = post(
        502, id='youtube-UCBJycsmduvYEL83R_U4JriQ:vid502', source_id='youtube-UCBJycsmduvYEL83R_U4JriQ',
        url='https://www.youtube.com/watch?v=vid502',
        lang='en', title='iPhone 17 Pro Max Review',
        summary='Testing iPhone 17 Pro Max and Google Cloud benchmarks.',
        body='SECRET_YT_BODY_LEAK_MARKER Full untranslated YouTube description text with many English sentences. ' * 15,
        blocks=[{'type': 'p', 'text': 'SECRET_YT_BLOCK_LEAK_MARKER Untranslated video transcript block.'}],
        translated=True,
        translation={'title': 'iPhone 17 Pro Max 深度评测！#shorts',
                     'summary': '实测 iPhone 17 Pro Max 续航与 Google Cloud 同步表现，详情见 https://example.test/yt502',
                     'engine': 'synthetic', 'label': '机器翻译'},
    )
    yt_post['blogger'] = {**yt_post['blogger'], 'platform': 'youtube', 'handle': 'UCBJycsmduvYEL83R_U4JriQ', 'display_name': 'MKBHD'}

    output = publish(blog_post, yt_post)
    assert set(index(output)) == {blog_post['id'], yt_post['id']}
    bloggers = {row['id']: row for row in blogger_items(output)}
    for ident in (blog_post['id'], yt_post['id']):
        assert bloggers[ident]['body'] == ''
        assert bloggers[ident]['blocks'] == []
        assert bloggers[ident]['translated'] is True
        assert bloggers[ident]['translation']['body'] == ''
    search_ids = {entry['id'] for entry in json.loads((output / 'data/search-index.json').read_text())['entries']}
    assert search_ids == {blog_post['id'], yt_post['id']}
    rss_titles = [node.text for node in ElementTree.parse(output / 'rss.xml').findall('./channel/item/title')]
    assert set(rss_titles) == {'使用 Claude Code 搭建工作流', 'iPhone 17 Pro Max 深度评测！#shorts'}
    exported = public_text(output, include_orig=True)
    assert not (output / 'data' / 'orig').exists()
    for secret in ('SECRET_BLOG_BODY_LEAK_MARKER', 'SECRET_BLOG_BLOCK_LEAK_MARKER',
                   'SECRET_YT_BODY_LEAK_MARKER', 'SECRET_YT_BLOCK_LEAK_MARKER',
                   'Building Claude Code Workflows', 'Testing iPhone 17 Pro Max'):
        assert secret not in exported


def test_foreign_preview_policy_cards_publish_without_body_and_leak_zero_english(publish):
    from rebang.bloggers.subscriptions import excerpt

    raw_blog = excerpt(post(
        503, id='blog-interconnects:503', source_id='blog-interconnects',
        url='https://www.interconnects.ai/p/post-503',
        lang='en', title='Inside OpenAI API and Google Cloud',
        summary='An analysis of OpenAI API pricing versus Google Cloud TPU.',
        body='SECRET_PREVIEW_POLICY_BODY Must never be published.',
        blocks=[{'type': 'p', 'text': 'SECRET_PREVIEW_POLICY_BLOCK Must never be published.'}],
        translated=True,
        translation={'title': '解析 OpenAI API 与 Google Cloud 竞争格局',
                     'summary': '对比 OpenAI API 定价策略与 Google Cloud 推理成本（LLM）。',
                     'engine': 'synthetic', 'label': '机器翻译'},
    ))
    raw_blog['blogger'] = {**raw_blog['blogger'], 'platform': 'blog', 'handle': 'interconnects', 'display_name': 'Interconnects'}

    raw_yt = excerpt(post(
        504, id='youtube-UC7_gcs09iThXybpVgjHZ_7g:vid504', source_id='youtube-UC7_gcs09iThXybpVgjHZ_7g',
        url='https://www.youtube.com/watch?v=vid504',
        lang='en', title='Dark Matter Explained',
        summary='How new telescopes observe dark matter.',
        body='SECRET_PREVIEW_YT_BODY Must never be published.',
        translated=True,
        translation={'title': '暗物质究竟是什么？（PBS Space Time）',
                     'summary': '介绍最新望远镜观测结果，参考论文（Graves et al. 2016）。',
                     'engine': 'synthetic', 'label': '机器翻译'},
    ))
    raw_yt['blogger'] = {**raw_yt['blogger'], 'platform': 'youtube', 'handle': 'UC7_gcs09iThXybpVgjHZ_7g', 'display_name': 'PBS Space Time'}

    output = publish(raw_blog, raw_yt)
    assert set(index(output)) == {raw_blog['id'], raw_yt['id']}
    bloggers = {row['id']: row for row in blogger_items(output)}
    for ident in (raw_blog['id'], raw_yt['id']):
        assert bloggers[ident]['body'] == ''
        assert bloggers[ident]['blocks'] == []
    exported = public_text(output, include_orig=True)
    assert not (output / 'data' / 'orig').exists()
    for secret in ('SECRET_PREVIEW_POLICY_BODY', 'SECRET_PREVIEW_POLICY_BLOCK', 'SECRET_PREVIEW_YT_BODY',
                   'Inside OpenAI API', 'Dark Matter Explained', 'How new telescopes'):
        assert secret not in exported


def test_translated_proper_nouns_pass_while_untranslated_clauses_and_non_preview_bodies_stay_blocked(publish):
    allowed = [
        post(510, id='blog-karpathy:510', source_id='blog-karpathy', url='https://example.test/510',
             lang='en', title='English title 510', summary='English summary 510', body='Long English body 510.',
             translated=True,
             translation={'title': 'Claude Code 发布新功能',
                          'summary': '介绍 Claude Code 与 OpenAI API 及 Google Cloud 的协作方案。',
                          'engine': 'synthetic', 'label': '机器翻译'},
             blogger={**post(510)['blogger'], 'platform': 'blog', 'handle': 'karpathy'}),
        post(511, id='youtube-UCBJycsmduvYEL83R_U4JriQ:511', source_id='youtube-UCBJycsmduvYEL83R_U4JriQ',
             url='https://example.test/511', lang='en', title='English title 511', summary='English summary 511',
             body='Long English body 511.', translated=True,
             translation={'title': 'iPhone 17 Pro Max 对比 OLED iPad Mini 上手体验',
                          'summary': '评测 iPhone 17 Pro Max 与 Apple Watch 的联动表现，支持 Node.js 工具。',
                          'engine': 'synthetic', 'label': '机器翻译'},
             blogger={**post(511)['blogger'], 'platform': 'youtube', 'handle': 'UCBJycsmduvYEL83R_U4JriQ'}),
    ]
    blocked = [
        # Untranslated English title on blog
        post(520, id='blog-karpathy:520', source_id='blog-karpathy', url='https://example.test/520',
             lang='en', title='Untranslated English Blog Headline', summary='English summary 520',
             body='Long English body 520.', translated=True,
             translation={'title': 'Untranslated English Blog Headline', 'summary': '中文摘要。',
                          'engine': 'synthetic', 'label': '机器翻译'},
             blogger={**post(520)['blogger'], 'platform': 'blog', 'handle': 'karpathy'}),
        # Translated title + summary with an untranslated English sentence mixed in
        post(521, id='blog-karpathy:521', source_id='blog-karpathy', url='https://example.test/521',
             lang='en', title='English title 521', summary='English summary 521', body='Long English body 521.',
             translated=True,
             translation={'title': '中文标题。This entire sentence stayed in English.',
                          'summary': '完整中文摘要。', 'engine': 'synthetic', 'label': '机器翻译'},
             blogger={**post(521)['blogger'], 'platform': 'blog', 'handle': 'karpathy'}),
        # Translated summary with untranslated English paragraph
        post(522, id='youtube-UCBJycsmduvYEL83R_U4JriQ:522', source_id='youtube-UCBJycsmduvYEL83R_U4JriQ',
             url='https://example.test/522', lang='en', title='English title 522', summary='English summary 522',
             body='Long English body 522.', translated=True,
             translation={'title': '中文视频标题',
                          'summary': '中文导语。\nAn untranslated whole English paragraph remained here.',
                          'engine': 'synthetic', 'label': '机器翻译'},
             blogger={**post(522)['blogger'], 'platform': 'youtube', 'handle': 'UCBJycsmduvYEL83R_U4JriQ'}),
        # Untranslated foreign X post
        post(523, url='https://example.test/523', lang='en', title='',
             summary='Untranslated English X post body.', body='Untranslated English X post body.'),
        # Foreign X post with only title+summary translated (missing body translation) -> MUST remain blocked
        post(524, url='https://example.test/524', lang='en', title='English X title',
             summary='English X summary', body='Long untranslated English X post body with extra details.',
             translated=True,
             translation={'title': '中文推文标题', 'summary': '中文推文摘要。',
                          'engine': 'synthetic', 'label': '机器翻译'}),
        # Non-preview foreign web article missing body translation -> MUST remain blocked
        news('bbc-world', 'current', 525, url='https://example.test/525', lang='en',
             title='English news headline', summary='English news summary',
             body='Full untranslated English article body with additional details.',
             web_body_source='article', translated=True,
             translation={'title': '中文新闻标题', 'summary': '中文新闻摘要。',
                          'summary_source': 'English news summary', 'engine': 'synthetic', 'label': '机器翻译'}),
        # Blog preview card with missing summary translation when source summary is English -> MUST remain blocked
        post(526, id='blog-simonw:526', source_id='blog-simonw', url='https://example.test/526',
             lang='en', title='English blog title', summary='Untranslated English summary',
             body='Long English body.', translated=True,
             translation={'title': '中文博客标题', 'summary': '', 'engine': 'synthetic', 'label': '机器翻译'},
             blogger={**post(526)['blogger'], 'platform': 'blog', 'handle': 'simonw'}),
        # Bracketed English sentence inside translation -> MUST remain blocked
        post(527, id='blog-karpathy:527', source_id='blog-karpathy', url='https://example.test/527',
             lang='en', title='English title 527', summary='English summary 527', body='Long English body 527.',
             translated=True,
             translation={'title': '中文标题（Coming soon.）', 'summary': '完整中文摘要。',
                          'engine': 'synthetic', 'label': '机器翻译'},
             blogger={**post(527)['blogger'], 'platform': 'blog', 'handle': 'karpathy'}),
    ]
    output = publish(*allowed, *blocked)
    assert set(index(output)) == {item['id'] for item in allowed}
    exported = public_text(output, include_orig=True)
    assert not (output / 'data' / 'orig').exists()
    for leak in ('Untranslated English Blog Headline', 'This entire sentence stayed in English',
                 'An untranslated whole English paragraph', 'Untranslated English X post',
                 'Full untranslated English article body', 'Coming soon.'):
        assert leak not in exported

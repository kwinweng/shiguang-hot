"""Synthetic end-to-end regression suite for the 6 live-verified finance feeds (e653).

No network access, no real tg.db, no secrets. Covers:
- Channel & blogger configuration preservation (exact 6 approved feeds; excludes unreachable Noahpinion/Klement).
- Full-page verification (including Of Dollars And Data whose RSS description exceeds HAVE_BODY_CHARS).
- Full-scope Substack/HTML paywall rejection (paid preview 2.6k-4.5k chars rejected; free fulltext accepted).
- Unified Chinese public publication gate (untranslated/partial English held; proper-noun Chinese released; native zh released).
- Static site build (channel/finance/page-1.json, id-index.json), search-index.json, rss.xml, and push loader.
"""
from __future__ import annotations

import json
from datetime import timedelta
from importlib import import_module

from rebang.chinese_news import needs_translation, public_item, site_item
from rebang.contract import load_bloggers, load_channels, validate_items_envelope
from rebang.ingest.core import collect
from rebang.push.load import load_published_items
from rebang.site import builder
from tests.rebang_site_testdata import NOW

FINANCE_FEEDS = {
    'of-dollars-and-data': ('Of Dollars And Data', 'https://ofdollarsanddata.com/feed/'),
    'liberty-street-economics': ('Liberty Street Economics', 'https://libertystreeteconomics.newyorkfed.org/feed/'),
    'conversable-economist': ('Conversable Economist', 'https://conversableeconomist.com/feed/'),
    'chattymoney': ('ChattyMoney', 'https://chattymoney.com/feed/'),
    'pekingnology': ('Pekingnology', 'https://www.pekingnology.com/feed'),
    'net-interest': ('Net Interest', 'https://www.netinterest.co/feed'),
}
EN_FINANCE_FEEDS = set(FINANCE_FEEDS) - {'chattymoney'}


def _rss(title, entries):
    items = []
    for entry in entries:
        items.append(
            f'<item><title>{entry["title"]}</title>'
            f'<link>{entry["url"]}</link>'
            f'<guid>{entry["guid"]}</guid>'
            f'<pubDate>{entry["pubDate"]}</pubDate>'
            f'<description><![CDATA[{entry["desc"]}]]></description></item>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<rss version="2.0"><channel><title>{title}</title>'
        + ''.join(items)
        + '</channel></rss>'
    ).encode('utf-8')


def test_finance_channel_has_exact_six_verified_feeds_and_preserves_existing_sources():
    channels = {row['slug']: row for row in load_channels()['channels']}
    assert list(channels) == ['current', 'finance', 'tech-ai', 'digital', 'tools']
    finance_sources = channels['finance']['sources']
    tg_ids = [s['id'] for s in finance_sources if s['type'] == 'telegram']
    assert tg_ids == []
    feeds = {s['id']: (s['name'], s['url']) for s in finance_sources if s['type'] == 'feed'}
    assert feeds == FINANCE_FEEDS
    assert 'noahpinion' not in feeds
    assert 'klement-on-investing' not in feeds
    # Blogger platform counts include the migrated 19 telegram channels while preserving all other platforms.
    counts = {p['id']: len(p['accounts']) for p in load_bloggers()['platforms']}
    assert counts == {'telegram': 19, 'x': 62, 'blog': 16, 'jike': 9, 'weibo': 6, 'wechat': 6, 'youtube': 17}


def test_six_finance_feeds_full_pipeline_paywall_translation_site_search_and_push(tmp_path, monkeypatch):
    archive_mod = import_module('rebang.archive.build')
    monkeypatch.setattr(archive_mod, 'DEFAULT_ARCHIVE_DIR', tmp_path / 'private-archive')

    pub = 'Sun, 15 Nov 2026 10:00:00 +0000'
    long_rss_excerpt = ('This RSS excerpt is deliberately longer than eight hundred characters to simulate '
                        'a truncated WordPress feed preview that still requires full page verification. ' * 16).strip()
    assert len(long_rss_excerpt) > 1200

    # Synthetic article HTML bodies for all 6 sources + 1 paid Substack preview on Net Interest.
    odad_url = 'https://ofdollarsanddata.com/synthetic-wealth-study/'
    lse_url = 'https://libertystreeteconomics.newyorkfed.org/2026/11/synthetic-bond-market/'
    conv_url = 'https://conversableeconomist.com/2026/11/synthetic-pricing-notes/'
    chatty_url = 'https://chattymoney.com/synthetic-tax-guide/'
    pek_url = 'https://www.pekingnology.com/p/synthetic-industrial-policy'
    net_free_url = 'https://www.netinterest.co/p/synthetic-buffett-retrospective'
    net_paid_url = 'https://www.netinterest.co/p/synthetic-paid-banks-note'

    odad_body = ('Synthetic wealth analysis examining household net worth distributions and real wages. ' * 28).strip()
    lse_body = ('Synthetic Federal Reserve research examining corporate bond issuance and bank credit growth. ' * 24).strip()
    conv_body = ('Synthetic economics essay exploring algorithmic pricing and market competition dynamics. ' * 24).strip()
    chatty_body = ('这篇合成中文财经全文系统梳理了美股指数基金配置、税务抵扣与现金流规划的完整步骤。' * 24).strip()
    pek_body = ('Synthetic policy analysis reviewing technology investment and domestic demand subsidies. ' * 24).strip()
    net_free_body = ('Synthetic financial history tracing Berkshire Hathaway capital allocation over six decades. ' * 28).strip()
    net_paid_preview = ('Synthetic banking preview discussing cyber resilience across global clearing networks. ' * 42).strip()
    assert 3000 <= len(net_paid_preview) <= 4500

    http_responses = {
        'https://ofdollarsanddata.com/feed/': _rss('Of Dollars And Data', [{
            'title': 'Synthetic Wealth Thresholds', 'url': odad_url, 'guid': 'odad-1',
            'pubDate': pub, 'desc': long_rss_excerpt,
        }]),
        'https://libertystreeteconomics.newyorkfed.org/feed/': _rss('Liberty Street Economics', [{
            'title': 'Synthetic Corporate Bond Growth', 'url': lse_url, 'guid': 'lse-1',
            'pubDate': pub, 'desc': 'Short Fed research teaser.',
        }]),
        'https://conversableeconomist.com/feed/': _rss('Conversable Economist', [{
            'title': 'Synthetic Algorithmic Pricing', 'url': conv_url, 'guid': 'conv-1',
            'pubDate': pub, 'desc': 'Short economics blog teaser.',
        }]),
        'https://chattymoney.com/feed/': _rss('ChattyMoney', [{
            'title': '合成年度税务与401(k)清单', 'url': chatty_url, 'guid': 'chatty-1',
            'pubDate': pub, 'desc': '这是一段简短的中文财经摘要。',
        }]),
        'https://www.pekingnology.com/feed': _rss('Pekingnology', [{
            'title': 'Synthetic Policy Review', 'url': pek_url, 'guid': 'pek-1',
            'pubDate': pub, 'desc': 'Short policy newsletter teaser.',
        }]),
        'https://www.netinterest.co/feed': _rss('Net Interest', [
            {
                'title': 'Synthetic Paid Preview', 'url': net_paid_url, 'guid': 'net-paid',
                'pubDate': pub, 'desc': 'Short paid teaser.',
            },
            {
                'title': 'Synthetic Free Retrospective', 'url': net_free_url, 'guid': 'net-free',
                'pubDate': pub, 'desc': 'Short free teaser.',
            },
        ]),
        odad_url: f'<html><body><article><p>{odad_body}</p></article></body></html>'.encode('utf-8'),
        lse_url: f'<html><body><article><p>{lse_body}</p></article></body></html>'.encode('utf-8'),
        conv_url: f'<html><body><article><p>{conv_body}</p></article></body></html>'.encode('utf-8'),
        chatty_url: f'<html><body><article><p>{chatty_body}</p></article></body></html>'.encode('utf-8'),
        pek_url: (
            '<html><head><script>window._preloads = JSON.parse("{\\"post\\":{\\"audience\\":\\"everyone\\"}}");</script></head>'
            f'<body><article><p>{pek_body}</p></article></body></html>'
        ).encode('utf-8'),
        net_free_url: (
            '<html><head><script>window._preloads = JSON.parse("{\\"post\\":{\\"audience\\":\\"everyone\\"}}");</script></head>'
            f'<body><article><p>{net_free_body}</p></article></body></html>'
        ).encode('utf-8'),
        net_paid_url: (
            '<html><head><script>window._preloads = JSON.parse("{\\"post\\":{\\"audience\\":\\"only_paid\\"}}");</script></head>'
            f'<body><main><article><p>{net_paid_preview}</p></article>'
            '<div class="paywall" data-testid="paywall">'
            '<h2 class="paywall-title">This post is for paid subscribers</h2>'
            '<p>Already a paid subscriber? Sign in</p></div></main></body></html>'
        ).encode('utf-8'),
    }

    fetched_urls = []

    def fake_http_get(url, _now):
        fetched_urls.append(url)
        if url in http_responses:
            return http_responses[url]
        raise OSError('offline')

    # Phase 1: Collect with empty translation cache -> paid preview rejected, untranslated English held, native zh ready.
    seen_translation_inputs = []

    def empty_translator(texts, _src='en', _kinds=None):
        seen_translation_inputs.extend(texts)
        return None

    env1 = collect(
        NOW, fetch=True, db=tmp_path / 'missing-tg.db', cache=tmp_path / 'cache1',
        http_get=fake_http_get, inbox_loader=lambda *_: [],
        translator=(empty_translator, 'synthetic'),
    )
    assert validate_items_envelope(env1) == []
    # Verify Of Dollars And Data forced full-page fetch despite long RSS excerpt (> HAVE_BODY_CHARS).
    assert odad_url in fetched_urls
    by_id1 = {item['id']: item for item in env1['items']}
    assert by_id1['of-dollars-and-data:odad-1']['web_body_source'] == 'article'
    assert 'Synthetic wealth analysis' in by_id1['of-dollars-and-data:odad-1']['body']
    assert by_id1['net-interest:net-paid']['web_body_source'] == 'paid_preview'
    assert by_id1['net-interest:net-free']['web_body_source'] == 'article'
    assert by_id1['chattymoney:chatty-1']['web_body_source'] == 'article'
    assert not needs_translation(by_id1['chattymoney:chatty-1'])
    # Paid preview must NEVER be sent to translator.
    assert all('Synthetic Paid Preview' not in text and 'clearing networks' not in text for text in seen_translation_inputs)
    assert public_item(by_id1['net-interest:net-paid']) is None
    assert site_item(by_id1['net-interest:net-paid']) is None

    in1, out1 = tmp_path / 'in1', tmp_path / 'out1'
    in1.mkdir()
    (in1 / 'ingest.json').write_text(json.dumps(env1, ensure_ascii=False), encoding='utf-8')
    builder.build(out1, in1, now=NOW, web_dir=None, hot_archive_dir=None, public_base='https://news.example.test/')
    idx1 = json.loads((out1 / 'data/id-index.json').read_text(encoding='utf-8'))
    search1 = json.loads((out1 / 'data/search-index.json').read_text(encoding='utf-8'))
    pushed1 = {item['id'] for item in load_published_items(out1, now=NOW, archive_dir=tmp_path / 'private-archive')}
    # Only native Chinese ChattyMoney is public; all 5 untranslated English articles + paid preview are withheld.
    assert set(idx1) == {'chattymoney:chatty-1'}
    assert {e['id'] for e in search1['entries']} == {'chattymoney:chatty-1'}
    assert pushed1 == {'chattymoney:chatty-1'}

    # Phase 2: Partial translation (leaked English sentence in body) must STILL be blocked across site/search/push.
    partial_map = {
        'Synthetic Wealth Thresholds': '合成财富门槛分析',
        'Synthetic Corporate Bond Growth': '合成企业债增长研究',
        'Synthetic Algorithmic Pricing': '合成算法定价观察',
        'Synthetic Policy Review': '合成产业政策观察',
        'Synthetic Free Retrospective': '合成巴菲特回顾长文',
        'Short Fed research teaser.': '美联储研究简短摘要。',
        'Short economics blog teaser.': '经济学博客简短摘要。',
        'Short policy newsletter teaser.': '政策简报简短摘要。',
        'Short free teaser.': '免费长文简短摘要。',
        by_id1['of-dollars-and-data:odad-1']['summary']: '财富门槛研究摘要。',
        by_id1['of-dollars-and-data:odad-1']['body']: '第一段中文分析。This sentence stayed untranslated in English.',
    }

    def partial_translator(texts, _src='en', _kinds=None):
        out = [partial_map.get(t) for t in texts]
        return (out, 'synthetic') if any(out) else None

    env2 = collect(
        NOW + timedelta(minutes=1), fetch=False, db=tmp_path / 'missing-tg.db', cache=tmp_path / 'cache1',
        http_get=fake_http_get, inbox_loader=lambda *_: [],
        translator=(partial_translator, 'synthetic'),
    )
    in2, out2 = tmp_path / 'in2', tmp_path / 'out2'
    in2.mkdir()
    (in2 / 'ingest.json').write_text(json.dumps(env2, ensure_ascii=False), encoding='utf-8')
    builder.build(out2, in2, now=NOW + timedelta(minutes=1), web_dir=None, hot_archive_dir=None,
                  public_base='https://news.example.test/')
    idx2 = json.loads((out2 / 'data/id-index.json').read_text(encoding='utf-8'))
    assert set(idx2) == {'chattymoney:chatty-1'}

    # Phase 3: Complete Chinese translations (including proper nouns like Fed, S&P 500, ETF, Warren Buffett) ->
    # all 6 verified sources appear in finance channel, search index, rss, and push; paid preview stays blocked.
    full_map = {
        **partial_map,
        by_id1['of-dollars-and-data:odad-1']['body']: '这篇合成全文用 S&P 500 与美国家庭资产数据拆解了不同收入分层的真实门槛，并给出长期复利测算。',
        by_id1['liberty-street-economics:lse-1']['body']: '这篇合成全文基于 Fed 债券市场统计，对比了企业债扩张周期与传统银行信贷增速的结构变化。',
        by_id1['conversable-economist:conv-1']['body']: '这篇合成全文讨论了算法定价在零售与航空领域的三项竞争机制，以及反垄断监管的实证观察。',
        by_id1['pekingnology:pek-1']['body']: '这篇合成全文梳理了国内科技投资与消费补贴政策的传导路径，并汇总了多位研究者的公开观点。',
        by_id1['net-interest:net-free']['body']: '这篇合成全文回顾了 Warren Buffett 执掌 Berkshire Hathaway 六十年的资本配置与 ETF 基准表现。',
    }

    def full_translator(texts, _src='en', _kinds=None):
        out = [full_map.get(t) for t in texts]
        return (out, 'synthetic') if any(out) else None

    env3 = collect(
        NOW + timedelta(minutes=2), fetch=False, db=tmp_path / 'missing-tg.db', cache=tmp_path / 'cache1',
        http_get=fake_http_get, inbox_loader=lambda *_: [],
        translator=(full_translator, 'synthetic'),
    )
    assert validate_items_envelope(env3) == []
    in3, out3 = tmp_path / 'in3', tmp_path / 'out3'
    in3.mkdir()
    (in3 / 'ingest.json').write_text(json.dumps(env3, ensure_ascii=False), encoding='utf-8')
    builder.build(out3, in3, now=NOW + timedelta(minutes=2), web_dir=None, hot_archive_dir=None,
                  public_base='https://news.example.test/')

    expected_ids = {
        'of-dollars-and-data:odad-1',
        'liberty-street-economics:lse-1',
        'conversable-economist:conv-1',
        'chattymoney:chatty-1',
        'pekingnology:pek-1',
        'net-interest:net-free',
    }
    idx3 = json.loads((out3 / 'data/id-index.json').read_text(encoding='utf-8'))
    assert set(idx3) == expected_ids
    assert 'net-interest:net-paid' not in idx3

    finance_page = json.loads((out3 / 'data/channel/finance/page-1.json').read_text(encoding='utf-8'))
    finance_items = {row['id']: row for row in finance_page['items']}
    assert set(finance_items) == expected_ids
    for sid in FINANCE_FEEDS:
        matched = [row for row in finance_items.values() if row['source_id'] == sid]
        assert len(matched) == 1, sid
        assert matched[0]['chinese_release'] is True
        assert matched[0]['body'].strip() and len(matched[0]['body']) >= 35
        assert matched[0]['translated'] is (sid in EN_FINANCE_FEEDS)

    search3 = json.loads((out3 / 'data/search-index.json').read_text(encoding='utf-8'))
    assert {e['id'] for e in search3['entries']} == expected_ids
    rss_text = (out3 / 'rss.xml').read_text(encoding='utf-8')
    assert 'Synthetic Paid Preview' not in rss_text
    assert 'This post is for paid subscribers' not in rss_text
    pushed3 = {item['id'] for item in load_published_items(out3, now=NOW + timedelta(minutes=2),
                                                           archive_dir=tmp_path / 'private-archive')}
    assert pushed3 == expected_ids


def test_liberty_street_bibtex_and_chattymoney_wordpress_rss_end_to_end(tmp_path, monkeypatch):
    from rebang.chinese_news import public_text

    archive_mod = import_module('rebang.archive.build')
    monkeypatch.setattr(archive_mod, 'DEFAULT_ARCHIVE_DIR', tmp_path / 'private-archive')

    pub = 'Sun, 15 Nov 2026 10:00:00 +0000'
    lse_url = 'https://libertystreeteconomics.newyorkfed.org/2026/11/synthetic-bibtex-post/'
    chatty_url = 'https://chattymoney.com/synthetic-wp-footer/'
    odad_url = 'https://ofdollarsanddata.com/synthetic-en-wp-footer/'

    lse_prose = ('Synthetic Federal Reserve analysis examining corporate bond yields, bank lending spreads, and liquidity cycles. ' * 24).strip()
    lse_bibtex = (
        '@article{BoyarchenkoElias2026,\n'
        '  author = {Boyarchenko, Nina and Elias, Leonardo},\n'
        '  title = {{Corporate} {Bond} {Yields} and {Bank} {Credit}},\n'
        '  journal = {Liberty Street Economics},\n'
        '  publisher = {Federal Reserve Bank of New York},\n'
        '  year = {2026},\n'
        '  month = {November},\n'
        '  url = {https://libertystreeteconomics.newyorkfed.org/2026/11/synthetic-bibtex-post/}\n'
        '}'
    )
    chatty_body = ('这篇合成全中文财经文章系统梳理了美股指数基金配置、税务抵扣与现金流管理的完整实操步骤。' * 24).strip()
    odad_body = ('Synthetic English wealth study analyzing savings rates and equity returns over fifty years. ' * 24).strip()

    http_responses = {
        'https://libertystreeteconomics.newyorkfed.org/feed/': _rss('Liberty Street Economics', [{
            'title': 'Synthetic Bond Spreads', 'url': lse_url, 'guid': 'lse-bib',
            'pubDate': pub, 'desc': 'Short Fed research teaser.',
        }]),
        'https://chattymoney.com/feed/': _rss('ChattyMoney', [{
            'title': '合成401(k)与VOO税务指南', 'url': chatty_url, 'guid': 'chatty-wp',
            'pubDate': pub,
            'desc': (
                '<p>这是一段纯中文财经摘要，拆解美股账户税务优化。</p>'
                '<p>The post <a href="https://chattymoney.com/synthetic-wp-footer/">'
                '合成401(k)与VOO税务指南</a> appeared first on '
                '<a href="https://chattymoney.com">ChattyMoney</a>.</p>'
            ),
        }]),
        'https://ofdollarsanddata.com/feed/': _rss('Of Dollars And Data', [{
            'title': 'Synthetic Savings Rates', 'url': odad_url, 'guid': 'odad-wp',
            'pubDate': pub,
            'desc': (
                '<p>The post explores household savings rates across generations.</p>'
                '<p>The post <a href="https://ofdollarsanddata.com/synthetic-en-wp-footer/">'
                'Synthetic Savings Rates</a> appeared first on '
                '<a href="https://ofdollarsanddata.com">Of Dollars And Data</a>.</p>'
            ),
        }]),
        lse_url: (
            f'<html><body><article><p>{lse_prose}</p>'
            f'<h3>How to cite this post:</h3><pre>{lse_bibtex}</pre>'
            '</article></body></html>'
        ).encode('utf-8'),
        chatty_url: f'<html><body><article><p>{chatty_body}</p></article></body></html>'.encode('utf-8'),
        odad_url: f'<html><body><article><p>{odad_body}</p></article></body></html>'.encode('utf-8'),
    }

    def fake_http_get(url, _now):
        if url in http_responses:
            return http_responses[url]
        raise OSError('offline')

    # Translator mimics DeepSeek: keeps code-like @article verbatim if present, translates clean prose to Chinese.
    def realistic_translator(texts, _src='en', _kinds=None):
        translated = []
        for text in texts:
            if text == 'Synthetic Bond Spreads':
                translated.append('合成企业债利差研究')
            elif text == 'Short Fed research teaser.':
                translated.append('美联储研究简短摘要。')
            elif 'corporate bond yields' in text:
                if '@article{' in text:
                    translated.append('这篇合成中文长文分析了企业债收益率与银行信贷利差。\n\n' + lse_bibtex)
                else:
                    translated.append('这篇合成中文长文系统分析了企业债收益率、银行信贷利差与流动性周期的变化规律。')
            else:
                translated.append(None)
        return (translated, 'synthetic') if any(translated) else None

    env = collect(
        NOW, fetch=True, db=tmp_path / 'missing-tg.db', cache=tmp_path / 'cache',
        http_get=fake_http_get, inbox_loader=lambda *_: [],
        translator=(realistic_translator, 'synthetic'),
    )
    by_id = {item['id']: item for item in env['items']}

    # ChattyMoney Chinese article: footer stripped -> lang=zh (not mul), no translation needed, passes public_text.
    cm = by_id['chattymoney:chatty-wp']
    assert cm['lang'] == 'zh'
    assert 'appeared first on' not in cm['summary'].lower()
    assert not needs_translation(cm)
    assert public_text(cm['summary'])

    # Normal English article with WordPress RSS footer: NEVER misclassified as zh; untranslated -> stays blocked.
    odad = by_id['of-dollars-and-data:odad-wp']
    assert odad['lang'] == 'en'
    assert 'appeared first on' not in odad['summary'].lower()
    assert 'The post explores household savings rates' in odad['summary']
    assert needs_translation(odad)

    # Liberty Street Economics: BibTeX stripped at extraction -> clean Chinese translation passes public_text gate.
    lse = by_id['liberty-street-economics:lse-bib']
    assert '@article' not in lse['body']
    assert 'BoyarchenkoElias2026' not in lse['body']
    assert lse['translated'] is True
    assert public_text(lse['translation']['body'])

    in_dir, out_dir = tmp_path / 'in', tmp_path / 'out'
    in_dir.mkdir()
    (in_dir / 'ingest.json').write_text(json.dumps(env, ensure_ascii=False), encoding='utf-8')
    builder.build(out_dir, in_dir, now=NOW, web_dir=None, hot_archive_dir=None,
                  public_base='https://news.example.test/')
    idx = json.loads((out_dir / 'data/id-index.json').read_text(encoding='utf-8'))
    assert set(idx) == {'chattymoney:chatty-wp', 'liberty-street-economics:lse-bib'}
    assert 'of-dollars-and-data:odad-wp' not in idx

    # Cached RSS entry containing stale WordPress footer is also cleaned when fetch=False.
    cache_file = tmp_path / 'cache' / 'chattymoney.json'
    cached_payload = json.loads(cache_file.read_text(encoding='utf-8'))
    cached_payload['entries'][0]['summary'] = (
        '这是缓存里的纯中文摘要。 The post 旧缓存中文标题 appeared first on ChattyMoney .'
    )
    cache_file.write_text(json.dumps(cached_payload, ensure_ascii=False), encoding='utf-8')
    env_cached = collect(
        NOW + timedelta(minutes=1), fetch=False, db=tmp_path / 'missing-tg.db', cache=tmp_path / 'cache',
        http_get=fake_http_get, inbox_loader=lambda *_: [],
        translator=(realistic_translator, 'synthetic'),
    )
    cm_cached = {item['id']: item for item in env_cached['items']}['chattymoney:chatty-wp']
    assert cm_cached['lang'] == 'zh'
    assert 'appeared first on' not in cm_cached['summary'].lower()
    assert public_text(cm_cached['summary'])


def test_chattymoney_numeric_and_short_term_blocks_pass_while_english_sentences_stay_blocked(tmp_path, monkeypatch):
    from rebang.chinese_news import native_body, web_language
    from tests.rebang_site_testdata import news

    archive_mod = import_module('rebang.archive.build')
    monkeypatch.setattr(archive_mod, 'DEFAULT_ARCHIVE_DIR', tmp_path / 'private-archive')

    pub = 'Sun, 15 Nov 2026 10:00:00 +0000'
    chatty_url = 'https://chattymoney.com/synthetic-ibond-table/'
    chatty_lead = (
        '这篇合成全中文财经文章系统对比美国储蓄国债、美股宽基指数与退休账户的复合收益、年度限额及税后表现，'
        '帮助家庭在通胀周期里稳健规划美元资产与现金流。'
    ) * 4
    chatty_tail = (
        '综合以上表格各项指标可见，结合个人边际税率与资金使用期限分散配置，可以显著降低组合波动并提升长期复利效率。'
        '文章同时整理了常见申购窗口与赎回扣息规则供核对参考。'
    ) * 4
    chatty_html = (
        '<html><body><article>'
        f'<p>{chatty_lead}</p>'
        '<table>'
        '<thead><tr><th>资产类别</th><th>复合利率</th><th>年度限额</th><th>代码</th></tr></thead>'
        '<tbody>'
        '<tr><td>I bond</td><td>4.40%</td><td>$10,000</td><td>Series I</td></tr>'
        '<tr><td>美股大盘</td><td>10.20%</td><td>2,200</td><td>S&amp;P 500</td></tr>'
        '<tr><td>宽基指数</td><td>0.03%</td><td>N/A</td><td>VOO</td></tr>'
        '<tr><td>退休账户</td><td>—</td><td>$23,500</td><td>401(k)</td></tr>'
        '<tr><td>免税账户</td><td>+0.50%</td><td>$7,000</td><td>Roth IRA</td></tr>'
        '</tbody></table>'
        f'<p>{chatty_tail}</p>'
        '</article></body></html>'
    ).encode('utf-8')

    http_responses = {
        'https://chattymoney.com/feed/': _rss('ChattyMoney', [{
            'title': '2026年I bond利率与401(k)配置实操',
            'url': chatty_url,
            'guid': 'chatty-ibond-table',
            'pubDate': pub,
            'desc': (
                '<p>这是一段纯中文摘要，对比 I bond 4.40% 收益率与主流账户配置。</p>'
                '<p>The post <a href="https://chattymoney.com/synthetic-ibond-table/">'
                '2026年I bond利率与401(k)配置实操</a> appeared first on '
                '<a href="https://chattymoney.com">ChattyMoney</a>.</p>'
            ),
        }]),
        chatty_url: chatty_html,
    }

    def fake_http_get(url, _now):
        if url in http_responses:
            return http_responses[url]
        raise OSError('offline')

    seen_translation_inputs = []

    def failing_translator(texts, _src='en', _kinds=None):
        seen_translation_inputs.extend(texts)
        return None

    env = collect(
        NOW, fetch=True, db=tmp_path / 'missing-tg.db', cache=tmp_path / 'cache',
        http_get=fake_http_get, inbox_loader=lambda *_: [],
        translator=(failing_translator, 'synthetic'),
    )
    by_id = {item['id']: item for item in env['items']}
    cm = by_id['chattymoney:chatty-ibond-table']
    assert cm['lang'] == 'zh'
    assert cm['web_body_source'] == 'article'
    assert native_body(cm) is True
    assert needs_translation(cm) is False
    assert seen_translation_inputs == []
    table_block, = (b for b in cm['blocks'] if 'table' in b)
    table = table_block['table']
    assert table['rows'][0][:2] == [{'text': 'I bond', 'header': False}, {'text': '4.40%', 'header': False}]
    assert table['rows'][1][2] == {'text': '2,200', 'header': False}

    in_dir, out_dir = tmp_path / 'in', tmp_path / 'out'
    in_dir.mkdir()
    (in_dir / 'ingest.json').write_text(json.dumps(env, ensure_ascii=False), encoding='utf-8')
    builder.build(out_dir, in_dir, now=NOW, web_dir=None, hot_archive_dir=None,
                  public_base='https://news.example.test/')
    idx = json.loads((out_dir / 'data/id-index.json').read_text(encoding='utf-8'))
    assert set(idx) == {'chattymoney:chatty-ibond-table'}
    page = json.loads((out_dir / 'data/channel/finance/page-1.json').read_text(encoding='utf-8'))
    assert page['items'][0]['translated'] is False
    assert page['items'][0]['chinese_release'] is True
    assert table_block in page['items'][0]['blocks']

    # Multi-line plain body and block-level positive whitelist regression (finance terms, tickers, numerics).
    positive_passthrough_samples = [
        'I bond',
        'Series I',
        'S&P 500',
        '401(k)',
        'Roth IRA',
        'N/A',
        'VOO',
        'TIPS',
        '4.40%',
        '$10,000',
        '2026-05',
        '—',
    ]
    for idx_pos, ok_cell in enumerate(positive_passthrough_samples, 1):
        ok_blocks = news(
            'chattymoney', 'finance', 20 + idx_pos, lang='zh',
            title='美债与通胀保值债券笔记', summary='拆解最新利率变化。',
            body=f'本文整理美国储蓄国债最新利率数据。\n{ok_cell}\n适合稳健型长期持有。',
            blocks=[
                {'type': 'p', 'text': '本文整理美国储蓄国债最新利率数据。'},
                {'type': 'p', 'text': ok_cell},
                {'type': 'p', 'text': '适合稳健型长期持有。'},
            ],
            web_body_source='article',
        )
        assert native_body(ok_blocks) is True, ok_cell
        assert needs_translation(ok_blocks) is False, ok_cell
        assert web_language(ok_blocks) == 'zh', ok_cell

        ok_plain = dict(ok_blocks)
        ok_plain.pop('blocks')
        assert native_body(ok_plain) is True, ok_cell
        assert needs_translation(ok_plain) is False, ok_cell

    # Empty, whitespace-only, and invisible-format strings must never be treated as passthrough cells.
    from rebang.chinese_news import _is_native_passthrough_block
    for empty_case in ('', '   ', '\t\n', '\u200b'):
        assert _is_native_passthrough_block(empty_case) is False, repr(empty_case)

    # Red-team adversarial foreign/English samples MUST be 100% intercepted in both blocks and plain-text multiline.
    adversarial_english_blocks = [
        'Yields Rose 4.40%',
        'YIELDS ROSE 4.40%',
        'Stocks Plunge 5%',
        'Inflation Cools 3%',
        'I sold',
        'I bought',
        'I disagree',
        'Fed Cuts Rates',
        'Markets Crashed Today',
        'Доходность выросла 4.40%',
        'BREAKING',
        'CRASH',
        'Yields rose 4.40% after the Fed spoke.',
        'I bond rates hit 2,200 basis points.',
        'Buy I bonds now because inflation is rising.',
        'Inflation rose 4.40%',
        'Rates fell 2,200',
        'I paid $2,200',
        'I earned 4.40%',
        'The Federal Reserve held rates steady at 4.40%.',
        'Subscribe to continue reading',
        'Fed cuts rates',
        'Markets crashed',
        'Check out our latest guide on I bonds',
    ]
    for idx_case, bad_block in enumerate(adversarial_english_blocks, 1):
        mixed = news(
            'chattymoney', 'finance', 100 + idx_case, lang='zh',
            title='美债观察', summary='中文摘要。',
            body=f'这是一段中文导语。\n{bad_block}\n这是一段中文结语。',
            blocks=[
                {'type': 'p', 'text': '这是一段中文导语。'},
                {'type': 'p', 'text': '4.40%'},
                {'type': 'p', 'text': bad_block},
                {'type': 'p', 'text': '这是一段中文结语。'},
            ],
            web_body_source='article',
        )
        assert native_body(mixed) is False, bad_block
        assert needs_translation(mixed) is True, bad_block
        assert web_language(mixed) == 'mul', bad_block
        mixed['lang'] = web_language(mixed)
        assert site_item(mixed) is None, bad_block

        # Same adversarial sentence inside plain multi-line body (without blocks) must also be blocked.
        plain_bad = dict(mixed)
        plain_bad.pop('blocks')
        plain_bad['lang'] = 'zh'
        assert native_body(plain_bad) is False, bad_block
        assert needs_translation(plain_bad) is True, bad_block
        assert web_language(plain_bad) == 'mul', bad_block

    # Zero-Chinese body containing only short English terms + numbers must NEVER pass native_body.
    no_han_terms = news(
        'chattymoney', 'finance', 201, lang='zh',
        title='美债观察', summary='中文摘要。',
        body='I bond\n4.40%\nRoth IRA',
        blocks=[
            {'type': 'p', 'text': 'I bond'},
            {'type': 'p', 'text': '4.40%'},
            {'type': 'p', 'text': 'Roth IRA'},
        ],
        web_body_source='article',
    )
    assert native_body(no_han_terms) is False
    assert needs_translation(no_han_terms) is True

    # Untranslated English sentence inside img alt must also fail native_body.
    bad_alt = news(
        'chattymoney', 'finance', 202, lang='zh',
        title='美债观察', summary='中文摘要。',
        body='中文正文段落。',
        blocks=[
            {'type': 'p', 'text': '中文正文段落。'},
            {'type': 'img', 'src': 'https://example.invalid/chart.png', 'alt': 'Yields rose 4.40% after the Fed spoke.'},
        ],
        web_body_source='article',
    )
    assert native_body(bad_alt) is False
    assert needs_translation(bad_alt) is True

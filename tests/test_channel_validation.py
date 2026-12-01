"""Synthetic channel-list cases through the actual configuration loader."""
import json

import pytest

from rebang.contract import schema


@pytest.fixture
def load(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, 'HERE', tmp_path)
    schema._load.cache_clear()
    def read(cfg):
        (tmp_path / 'channels.json').write_text(json.dumps(cfg))
        return schema.load_channels()
    yield read
    schema._load.cache_clear()


def roster(*sources, excluded=()):
    return {'channels': [{'sources': [source]} for source in sources], 'excluded_sources': list(excluded)}


@pytest.mark.parametrize('url', [
    '', 'ftp://feed.test/rss', 'https://:443/rss', 'https://./rss', 'https://feed..test/rss',
    'https://feed.test:bad/rss', 'https://feed.test:/rss', 'https://feed.test:0/rss',
    'https://feed.test:65536/rss', 'https://-feed.test/rss', 'https://feed-.test/rss',
    'https://feed.test\\evil.test/rss', 'https://feed.test/a b', 'https://feed.test/a\nb',
    'https://feed.test/rss%', 'https://feed.test/?x=%zz', 'https://feed.test/#%2',
    'https://feed.test/a|b', 'https://feed.test/?x=[a]', 'https://feed.test/#foo#bar',
])
def test_invalid_source_url(load, url):
    with pytest.raises(schema.ContractError, match=r'feed-a.*url'):
        load(roster(dict(id='feed-a', url=url)))


@pytest.mark.parametrize('host', ['-bad.test', 'bad-.test', 'bad..test', 'media.test..', 'https://media.test', 'media.test:443', '127.0.0.1'])
def test_invalid_media_host(load, host):
    with pytest.raises(schema.ContractError, match=r'feed-a.*article_hosts'):
        load(roster(dict(id='feed-a', article_hosts=[host])))


@pytest.mark.parametrize('left,right', [('bbc.com', 'www.bbc.com'), ('www.bbc.com', 'bbc.com'),
                                        ('BBC.COM.', 'bbc.com'), ('bbc.com', 'WWW.BBC.COM.')])
@pytest.mark.parametrize('same_source', [False, True])
def test_duplicate_media_domain(load, left, right, same_source):
    a = dict(id='feed-a', article_hosts=[left])
    b = dict(id='feed-b', article_hosts=[right])
    if same_source:
        a['article_hosts'].append(right)
    with pytest.raises(schema.ContractError, match=r'article_hosts.*重复.*bbc\.com'):
        load(roster(a) if same_source else roster(a, b))


@pytest.mark.parametrize('cfg', [roster(dict(id='Foo'), dict(id='fOO')), roster(excluded=['Foo', 'fOO']),
                                 roster(dict(id='fOO'), excluded=['Foo'])])
def test_duplicate_source_id(load, cfg):
    with pytest.raises(schema.ContractError, match=r'ID 重复.*[Ff]'):
        load(cfg)


def test_returns_original_values_and_order(load):
    cfg = roster(dict(id='SourceB', url='https://Feed.Test.:443/a%7Cb;rss?format=xml&x=%23/ok?#q/next?', article_hosts=['WWW.BBC.COM.']),
                 dict(id='SourceA', url='http://[::1]:8080/rss', article_hosts=['bbc.co.uk']), excluded=['Old'])
    assert load(cfg) == cfg

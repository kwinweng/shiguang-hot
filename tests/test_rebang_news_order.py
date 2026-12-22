"""Offline build coverage for the public news lists (A-117)."""
import json
from importlib import import_module
from datetime import timedelta, timezone

import pytest

from rebang.site.builder import PAGE_SIZE, build
from tests.rebang_site_testdata import NOW, TG, envelope, img, news


@pytest.fixture(autouse=True)
def isolate_archive(tmp_path, monkeypatch):
    archive = import_module('rebang.archive.build')
    monkeypatch.setattr(archive, 'DEFAULT_ARCHIVE_DIR', tmp_path / 'archive')


def _build(root, rows):
    inputs = root / 'inputs'
    inputs.mkdir(parents=True)
    (inputs / 'news.json').write_text(json.dumps(envelope(rows)), encoding='utf-8')
    out = root / 'site'
    build(out, inputs, now=NOW, hot_archive_dir=root / 'hot')
    return out / 'data'


def _read(data, path):
    return json.loads((data / path).read_bytes())


def _feed(data, slug='current'):
    base = f'channel/{slug}'
    first = _read(data, f'{base}/page-1.json')
    return first['items'] + [item for n in range(2, first['pages'] + 1)
                             for item in _read(data, f'{base}/page-{n}.json')['items']]


def _at(minutes):
    return (NOW - timedelta(minutes=minutes)).isoformat()


def test_future_publication_uses_fetch_time_without_rewriting_payload(tmp_path):
    source = TG['current']
    future = news(source, 'current', 'future', minutes=-1, fetched_at=_at(25))
    newer = news(source, 'current', 'newer', minutes=10, fetched_at=_at(1))
    older = news(source, 'current', 'older', minutes=40, fetched_at=_at(0))
    rows = _feed(_build(tmp_path, [older, future, newer]))
    assert [row['id'] for row in rows] == [newer['id'], future['id'], older['id']]
    assert rows[1] == {**future, 'blocks': [], 'chinese_release': True, 'time_kind': 'first_seen'}


def test_unverified_time_uses_fetch_and_future_fetch_does_not_move_item_up(tmp_path):
    unverified = news(TG['current'], 'current', 'unverified', minutes=1,
                      published_at_verified=False, fetched_at=_at(25))
    neither = news(TG['current'], 'current', 'neither', minutes=-2, fetched_at=_at(-1))
    newest = news(TG['current'], 'current', 'new', minutes=10)
    oldest = news(TG['current'], 'current', 'old', minutes=40)
    data = _build(tmp_path, [neither, unverified, oldest, newest])
    assert [row['id'] for row in _feed(data)] == [newest['id'], unverified['id'], oldest['id'], neither['id']]


@pytest.mark.parametrize('bad_time', [None, 'invalid', '2026-11-15T19:59:00'])
def test_out_of_contract_publication_remains_rejected(tmp_path, bad_time):
    source = TG['current']
    good = news(source, 'current', 'good', minutes=10)
    rejected = news(source, 'current', 'rejected', fetched_at=_at(1))
    if bad_time is None:
        del rejected['published_at']
    else:
        rejected['published_at'] = bad_time
    data = _build(tmp_path, [rejected, good])
    assert _feed(data) == [{**good, 'blocks': [], 'chinese_release': True, 'time_kind': 'first_seen'}]
    assert set(_read(data, 'id-index.json')) == {good['id']}
    assert [row['id'] for row in _read(data, 'search-index.json')['entries']] == [good['id']]


@pytest.mark.parametrize('bad', ['19:55:00+07:60', '10:55:00-00:60', '19:55:00+0760',
                                 '19:55:00+24:00', '19:56:00+08:00:60'])
def test_bad_timezone_offset_uses_valid_fetch_time(tmp_path, bad):
    timestamp = '2026-11-15T' + bad
    a = news(TG['current'], 'current', 'bad-offset', published_at=timestamp, fetched_at=_at(30))
    b = news(TG['current'], 'current', 'good-offset', minutes=10)
    c = news(TG['current'], 'current', 'bad-fetch', minutes=-1, fetched_at=timestamp)
    data = _build(tmp_path, [a, b, c])
    expected = [b['id']]
    if bad != '19:55:00+24:00':  # Contract rejects this offset for both time fields.
        expected.extend((a['id'], c['id']))
    assert [row['id'] for row in _feed(data)] == expected


def test_source_time_and_equal_instants_order_every_channel(tmp_path):
    rows, expected = [], {}
    for slug, source in TG.items():
        if slug == 'world':  # legacy alias, not a public channel
            continue
        utc = (NOW - timedelta(minutes=10)).astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
        older = news(source, slug, 'older', minutes=20, fetched_at=_at(0))
        tied_a = news(source, slug, 'tie-a', published_at=utc, fetched_at=_at(2))
        tied_b = news(source, slug, 'tie-b', minutes=10, fetched_at=_at(3))
        rows.extend([older, tied_a, tied_b])
        expected[slug] = [row['id'] for row in (tied_b, tied_a, older)]
    for name, items in [('forward', rows), ('reverse', list(reversed(rows)))]:
        data = _build(tmp_path / name, items)
        for slug, ids in expected.items():
            assert [row['id'] for row in _feed(data, slug)] == ids


def test_reordering_across_pages_preserves_payloads_banners_and_deep_links(tmp_path):
    source, slug = TG['current'], 'current'
    banner = news(source, slug, 'banner', minutes=0, image=img('banner'))
    feed = [news(source, slug, f'{n:03}', minutes=n + 1) for n in range(PAGE_SIZE + 1)]
    feed[0]['fetched_at'] = _at(PAGE_SIZE + 3)
    moved = dict(feed[0], published_at_verified=False)
    baseline = _build(tmp_path / 'baseline', [banner, *feed])
    changed = _build(tmp_path / 'changed', [banner, moved, *feed[1:]])
    before, after = _feed(baseline), _feed(changed)
    assert [row['id'] for row in after] == [row['id'] for row in before[1:] + before[:1]]
    assert {row['id']: row for row in before} == {row['id']: row for row in after}
    before_channels = _read(baseline, 'meta.json')['channels']
    after_channels = _read(changed, 'meta.json')['channels']
    assert before_channels == after_channels
    assert next(channel for channel in after_channels if channel['slug'] == slug)['banner'][0]['id'] == banner['id']
    index = _read(changed, 'id-index.json')
    assert index[moved['id']] == 'channel/current/page-2.json'
    for row in after:
        assert row in _read(changed, index[row['id']])['items']

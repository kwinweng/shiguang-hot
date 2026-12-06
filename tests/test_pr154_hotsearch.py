import json
from importlib import import_module

import pytest

from rebang.contract.schema import check_hotsearch
from rebang.hotsearch import archive as hot_archive
from rebang.site import builder
from tests.rebang_site_testdata import NOW, envelope, hotsearch


def write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


@pytest.mark.parametrize('failure', [
    None, 'not_object', 'high_surrogate', 'low_surrogate', 'nested_surrogate',
    'nan', 'true_rank', 'false_rank', 'duplicate_id', 'bad_name', 'bad_label', 'bad_summary', 'bad_error',
])
def test_site_and_history_keep_good_hotsearch_providers(tmp_path, monkeypatch, failure):
    archive = import_module('rebang.archive.build')
    monkeypatch.setattr(archive, 'DEFAULT_ARCHIVE_DIR', tmp_path / 'items-archive')
    payload = hotsearch()
    title = '合成 📰'
    for p in payload['providers']:
        p.update(status='ok', items=[dict(rank=1, title=title, url='https://example.com/', hot_score=0)])
    provider = payload['providers'][1]
    entry = provider['items'][0]
    if failure == 'not_object':
        provider['items'] = [None]
    elif failure in ('high_surrogate', 'low_surrogate'):
        entry['title'] = '\ud800' if failure == 'high_surrogate' else '\udfff'
    elif failure == 'nested_surrogate':
        entry['extension'] = {'\ud800': ['合成']}
    elif failure == 'nan':
        entry['extension'] = float('nan')
    elif failure in ('true_rank', 'false_rank'):
        entry['rank'] = failure == 'true_rank'
    elif failure == 'duplicate_id':
        payload['providers'].append(provider.copy())
    elif failure in ('bad_name', 'bad_error'):
        provider[failure.removeprefix('bad_')] = {'toString': None}
    elif failure in ('bad_label', 'bad_summary'):
        key = 'hot_label' if failure == 'bad_label' else 'summary'
        entry[key] = {'toString': None}
    bad_entry = failure is not None
    write(tmp_path, 'input/hotsearch.json', json.dumps(payload))
    write(tmp_path, 'input/items.json', json.dumps(envelope([])))
    out = tmp_path / 'site'
    report = builder.build(out, tmp_path / 'input', now=NOW, web_dir=None,
                           hot_archive_dir=tmp_path / 'history')
    day = NOW.date().isoformat()
    assert report['hotsearch_archive']['saved'] == day
    assert bool(report['hotsearch']['errors']) == bad_entry
    for name in ('hotsearch.json', f'hotsearch/{day}.json'):
        rows = json.loads((out / 'data' / name).read_text())['providers']
        assert {p['id']: p['status'] for p in rows} == {
            'baidu': 'ok', 'zhihu': 'error' if bad_entry else 'ok', 'bilibili': 'ok',
        }
        assert all(p['items'][0]['hot_score'] == 0 for p in rows if p['status'] == 'ok')
        assert all(p['items'][0]['title'] == title for p in rows if p['status'] == 'ok')
        assert all(not p['items'] for p in rows if p['status'] == 'error')


@pytest.mark.parametrize('bad_value', ['\ud800', float('inf')])
def test_hotsearch_rejects_unwritable_envelope(bad_value):
    payload = hotsearch()
    payload['extension'] = bad_value
    snapshot, errors = check_hotsearch(payload)
    assert snapshot is None
    assert any('UTF-8' in error for error in errors)


@pytest.mark.parametrize('invalid_fields', [
    {'generated_at': '9999-12-31T23:00:00+00:00'},
    {'generated_at': '0001-01-01T00:00:00+14:00'},
    {'generated_at': '9999-12-31T23:00:00+00:00', 'extension': '\ud800'},
    {'providers': {}, 'generated_at': '2099-01-01T00:00:00+00:00'},
])
def test_bad_hotsearch_envelope_does_not_enter_archive_or_site_meta(tmp_path, monkeypatch, invalid_fields):
    archive = import_module('rebang.archive.build')
    monkeypatch.setattr(archive, 'DEFAULT_ARCHIVE_DIR', tmp_path / 'items-archive')
    payload = hotsearch()
    payload.update(invalid_fields)
    write(tmp_path, 'input/hotsearch.json', json.dumps(payload))
    write(tmp_path, 'input/items.json', json.dumps(envelope([])))
    out = tmp_path / 'site'
    report = builder.build(out, tmp_path / 'input', now=NOW, web_dir=None,
                           hot_archive_dir=tmp_path / 'history')
    assert report['hotsearch']['errors']
    assert report['hotsearch_archive']['saved'] is None
    assert json.loads((out / 'data/meta.json').read_text())['data_at'] == NOW.isoformat()
    current = json.loads((out / 'data/hotsearch.json').read_text())
    assert current['generated_at'] is None
    assert {provider['status'] for provider in current['providers']} == {'error'}


@pytest.mark.parametrize('old_case', ['bad_title', 'bad_name', 'wrong_day', 'overflow', 'bad_timestamp', 'newer'])
def test_existing_hotsearch_file_obeys_main_write_policy(tmp_path, old_case):
    # Characterize origin/main's overwrite rule with a positive score so that
    # comparison is independent of the separate zero-score compatibility change.
    payload = hotsearch()
    day = NOW.date().isoformat()
    payload['providers'] = [{
        'id': 'zhihu', 'name': '知乎热搜', 'status': 'ok',
        'items': [dict(rank=1, title='本次合成快照', url='https://example.com/', hot_score=8)],
    }]
    old = json.loads(json.dumps(payload))
    if old_case == 'bad_title':
        old['providers'][0]['items'][0]['title'] = None
    elif old_case == 'bad_name':
        old['providers'][0]['name'] = {'toString': None}
    elif old_case == 'wrong_day':
        old['generated_at'] = '2026-11-16T12:00:00+08:00'
    elif old_case == 'overflow':
        old['generated_at'] = '9999-12-31T23:00:00+00:00'
    elif old_case == 'bad_timestamp':
        old['generated_at'] = 'invalid'
    else:
        old['generated_at'] = '2026-11-15T21:00:00+08:00'
    path = write(tmp_path, f'{day}.json', json.dumps(old))
    before = path.read_bytes()
    result = hot_archive.save_snapshot(payload, tmp_path)
    if old_case == 'bad_timestamp':
        assert result == day
        assert json.loads(path.read_text(encoding='utf-8')) == payload
    else:
        assert result is None
        assert path.read_bytes() == before

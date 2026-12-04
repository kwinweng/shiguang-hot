import json
import shutil
from importlib import import_module
from pathlib import Path

import pytest

from rebang.site import builder
from tests.rebang_site_testdata import NOW, envelope, news


@pytest.mark.parametrize('missing_index', [False, True], ids=['existing-index', 'rebuild-index'])
def test_site_reads_old_archive_days_only_to_rebuild_missing_index(tmp_path, monkeypatch, missing_index):
    archive = import_module('rebang.archive.build')
    archive_dir = tmp_path / 'archive'
    reference_archive = tmp_path / 'reference-archive'
    old_date = '2026-11-13'
    previous_date = '2026-11-14'
    current_date = NOW.date().isoformat()
    old = news('bbc-world', 'current', 1, published_at=f'{old_date}T20:00:00+08:00')
    previous = news('bbc-world', 'current', 2, published_at=f'{previous_date}T20:00:00+08:00')
    moved = {**previous, 'published_at': NOW.isoformat(), 'title': '合成更新标题'}
    current = news('bbc-world', 'current', 3, minutes=10)

    standalone = tmp_path / 'standalone'
    summary = archive.build([old, previous], standalone, archive_dir, generated_at=NOW)
    assert summary['dates'] == [{'date': previous_date, 'count': 1}, {'date': old_date, 'count': 1}]
    assert summary['item_count'] == 2
    standalone_search = json.loads((standalone / 'data/search-index.json').read_bytes())
    assert [row['id'] for row in standalone_search['entries']] == [previous['id'], old['id']]

    old_day = archive_dir / f'{old_date}.json'
    old_bytes = old_day.read_bytes()
    if missing_index:
        (archive_dir / 'index.json').unlink()
    shutil.copytree(archive_dir, reference_archive)

    inp = tmp_path / 'in'
    inp.mkdir()
    (inp / 'ingest.json').write_text(json.dumps(envelope([current, moved])), encoding='utf-8')
    out, reference_out = tmp_path / 'out', tmp_path / 'reference-out'
    with monkeypatch.context() as patch:
        reference_report = {}

        def run_reference(items, out_dir, report):
            # Keep the default archive path as the full-scan byte-for-byte reference.
            reference_report.update(archive.build(items, out_dir, reference_archive, generated_at=NOW))

        patch.setattr(builder, '_run_archive', run_reference)
        builder.build(reference_out, inp, now=NOW, web_dir=None, hot_archive_dir=None)
    assert reference_report['dates'] == [{'date': current_date, 'count': 2}, {'date': old_date, 'count': 1}]
    assert reference_report['item_count'] == 3

    read_text = Path.read_text
    old_day_reads = []

    def track_old_day(self, *args, **kwargs):
        if self == old_day:
            old_day_reads.append(self)
        return read_text(self, *args, **kwargs)

    clock = archive._now_iso
    monkeypatch.setattr(archive, '_now_iso', lambda generated_at=None: clock(generated_at or NOW))
    monkeypatch.setattr(archive, 'DEFAULT_ARCHIVE_DIR', archive_dir)
    monkeypatch.setattr(Path, 'read_text', track_old_day)
    report = builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)
    assert report['archive'] == 'ok'

    search_bytes = (out / 'data/search-index.json').read_bytes()
    assert search_bytes == (reference_out / 'data/search-index.json').read_bytes()
    assert [row['id'] for row in json.loads(search_bytes)['entries']] == [moved['id'], current['id']]
    assert old_day.read_bytes() == old_bytes
    assert not (archive_dir / f'{previous_date}.json').exists()
    assert {path.name: path.read_bytes() for path in archive_dir.iterdir()} == {
        path.name: path.read_bytes() for path in reference_archive.iterdir()
    }
    assert json.loads((archive_dir / 'index.json').read_bytes())['ids'] == {
        old['id']: old_date, moved['id']: current_date, current['id']: current_date,
    }
    assert old_day_reads == ([old_day] if missing_index else [])


def test_unreadable_archive_day_still_fails_when_needed_for_index_rebuild(tmp_path, monkeypatch):
    archive = import_module('rebang.archive.build')
    archive_dir = tmp_path / 'archive'
    inp, out = tmp_path / 'in', tmp_path / 'out'
    inp.mkdir()
    archive_dir.mkdir()
    day = archive_dir / '2026-11-13.json'
    day.write_text('invalid JSON', encoding='utf-8')
    index = archive_dir / 'index.json'
    index.write_text(json.dumps({'ids': {'bbc-world:1': day.stem}}), encoding='utf-8')
    monkeypatch.setattr(archive, 'DEFAULT_ARCHIVE_DIR', archive_dir)

    assert builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)['archive'] == 'ok'
    with pytest.raises(json.JSONDecodeError):
        archive.build([], tmp_path / 'standalone', archive_dir, generated_at=NOW)
    index.unlink()
    with pytest.raises(json.JSONDecodeError):
        builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)

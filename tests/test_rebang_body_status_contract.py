import json
from datetime import datetime
from pathlib import Path

from rebang import archive
from rebang.site.builder import build, merge_items

NOW = datetime.fromisoformat('2026-11-24T20:00:00+08:00')


def test_internal_status_does_not_change_public_files_or_duplicate_comparison(tmp_path, monkeypatch):
    archive_build = archive.build
    monkeypatch.setattr(archive, 'build', lambda items, out, **kwargs: archive_build(
        items, out, archive_dir=tmp_path / (out.name + '-archive'), generated_at=NOW, **kwargs))
    inp = tmp_path / 'input'
    inp.mkdir()
    source = inp / 'items.json'
    sample = Path(__file__).parent / 'fixtures' / 'rebang' / 'contract' / 'items-valid.json'
    base = json.loads(sample.read_text())
    news = next(i for i in base['items'] if i['kind'] == 'news')
    post = next(i for i in base['items'] if i['kind'] == 'post')
    post['body_status'] = 'legacy-blogger-metadata'  # Outside the news contract; preserve as before.
    duplicate = inp / 'duplicate.json'
    old, new = tmp_path / 'old', tmp_path / 'new'
    source.write_text(json.dumps(base))
    duplicate.write_text(json.dumps(dict(base, items=[news])))
    build(old, inp, now=NOW, hot_archive_dir=tmp_path / 'hot-old')

    news['body_status'] = 'unknown'
    source.write_text(json.dumps(base))
    duplicate.write_text(json.dumps(dict(base, items=[dict(news, body_status='full')])))
    before = source.read_bytes(), duplicate.read_bytes()
    build(new, inp, now=NOW, hot_archive_dir=tmp_path / 'hot-new')
    assert (source.read_bytes(), duplicate.read_bytes()) == before
    assert {p.relative_to(old): p.read_bytes() for p in old.rglob('*') if p.is_file()} == {
        p.relative_to(new): p.read_bytes() for p in new.rglob('*') if p.is_file()
    }
    assert any(post['body_status'].encode() in p.read_bytes() for p in (new / 'data').rglob('*.json'))


def test_only_news_status_is_ignored_in_duplicate_comparison():
    sample = Path(__file__).parent / 'fixtures' / 'rebang' / 'contract' / 'items-valid.json'
    base = json.loads(sample.read_text())
    news = next(i for i in base['items'] if i['kind'] == 'news')
    marked = [dict(news, body_status=v) for v in ('unknown', 'full', {'invalid': True})]
    disputed = set()
    [merged] = merge_items([('test.json', dict(base, items=[news, *marked]))], {'files': []}, disputed_news=disputed)
    assert merged == news
    assert not disputed
    assert all('body_status' in item for item in marked)

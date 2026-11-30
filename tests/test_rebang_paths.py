import importlib.util
from pathlib import Path

from rebang.archive.build import DEFAULT_ARCHIVE_DIR
from rebang.bloggers import media, run, weibo, weread
from rebang.hotsearch import archive
from rebang.site import builder
from rebang.tgmeta import DEFAULT_STORE


def test_repository_defaults_do_not_follow_working_directory(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[1]
    data = root / 'var' / 'rebang'
    monkeypatch.chdir(tmp_path)
    assert DEFAULT_ARCHIVE_DIR == data / 'archive'
    assert archive.DEFAULT_DIR == builder.HOT_ARCHIVE_DIR == data / 'hotsearch-archive'
    assert builder.DEFAULT_IN == data / 'in'
    assert builder.FIXTURE_DIR == root / 'tests' / 'fixtures' / 'rebang' / 'contract'
    assert builder.WEB_DIR == root / 'web-v11'
    assert builder.ROOT == root
    assert media.MEDIA_DIR == data / 'media'
    assert run.YOUTUBE_CACHE == data / 'cache' / 'youtube-watch.json'
    assert weibo.DEFAULT_OUTPUT == data / 'weibo-crawler'
    assert weread.BOOKS_CACHE == data / 'cache' / 'weread-books.json'
    assert DEFAULT_STORE == data / 'cache' / 'tgmeta.json'


def test_local_media_root_is_resolved_at_call_time(monkeypatch, tmp_path):
    cwd = tmp_path / 'cwd'
    cwd.mkdir()
    later = tmp_path / 'later-root'
    (later / 'rebang' / 'site').mkdir(parents=True)
    (later / 'img').mkdir()
    picture = later / 'img' / 'a.webp'
    picture.write_bytes(b'x')
    site_link = tmp_path / 'site-link'
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(builder, '__file__', str(site_link / 'builder.py'))
    assert builder._resolve_local_path({'path': 'img/a.webp'}) == Path('img/a.webp')
    site_link.symlink_to(later / 'rebang' / 'site', target_is_directory=True)
    assert builder._resolve_local_path({'path': 'img/a.webp'}) == picture
    assert builder._resolve_local_path({'path': 'missing', 'rel': 'img/a.webp'}) == picture


def test_archive_default_uses_its_location_when_loaded(tmp_path):
    source = Path(__file__).resolve().parents[1] / 'rebang' / 'archive' / 'build.py'
    relocated_root = tmp_path / 'relocated'
    relocated = relocated_root / 'rebang' / 'archive' / 'build.py'
    relocated.parent.mkdir(parents=True)
    relocated.write_bytes(source.read_bytes())
    spec = importlib.util.spec_from_file_location('relocated_archive', relocated)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.DEFAULT_ARCHIVE_DIR == relocated_root / 'var' / 'rebang' / 'archive'

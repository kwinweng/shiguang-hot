import json

import pytest

from rebang.archive import build as build_archive
from rebang.ingest.core import apply_translation
from rebang.site import builder
from tests.rebang_site_testdata import NOW, envelope, news


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


@pytest.mark.parametrize('replaced', ['cover', 'body'])
def test_rebuild_with_same_path_image_replacement_keeps_old_body_translation_private(
    replaced, tmp_path, monkeypatch,
):
    incoming = tmp_path / 'in'
    incoming.mkdir()
    out = tmp_path / 'out'
    archive = tmp_path / 'archive'
    monkeypatch.setattr(builder, '_run_archive', lambda items, site, report: build_archive(items, site, archive))

    # One-pixel PPM images. Only the RGB bytes change on replacement.
    original = b'P6\n1 1\n255\n\xff\x00\x00'
    replacement = b'P6\n1 1\n255\n\x00\x00\xff'
    cover, figure = (tmp_path / f'{name}.ppm' for name in ('cover', 'figure'))
    for path in (cover, figure):
        path.write_bytes(original)
    cover_rel, figure_rel = 'media/synthetic/cover.ppm', 'media/synthetic/figure.ppm'
    item = news(
        'bbc-world', 'current', 'image-version', lang='en',
        title='Synthetic headline', summary='Synthetic preview', body='The original article text.',
        image_local={'path': str(cover), 'rel': cover_rel, 'width': 1, 'height': 1},
        blocks=[
            {'type': 'p', 'text': 'The original article text.'},
            {'type': 'img', 'src': 'https://example.test/figure.ppm', 'alt': 'Old source caption',
             'local': {'path': str(figure), 'rel': figure_rel}},
        ],
    )
    translations = {
        'Synthetic headline': '合成标题',
        'Synthetic preview': '合成摘要',
        'The original article text.': '旧版正文译文',
    }
    apply_translation([item], (lambda texts, lang: [translations[text] for text in texts], 'test'))
    assert item['translation']['body'] == '旧版正文译文'
    old_figure = item['translation']['blocks'][1]
    assert old_figure['local'] == {'path': str(figure), 'rel': figure_rel}
    # A legacy translated block may already carry a caption from the old image.
    old_figure['alt'] = '旧版正文图注'
    (incoming / 'ingest.json').write_text(json.dumps(envelope([item])), encoding='utf-8')

    for version in (original, replacement):
        path_to_replace = cover if replaced == 'cover' else figure
        path_to_replace.write_bytes(version)
        # Reuse the exact ingest envelope, including the old translation and image references.
        builder.build(out, incoming, now=NOW, web_dir=None, hot_archive_dir=None)
        data = out / 'data'
        detail_path = read(data / 'id-index.json')[item['id']]
        detail, = read(data / detail_path)['items']
        assert detail['id'] == item['id']
        assert detail['web_body_pending'] is True
        assert detail['body'] == ''
        assert detail['blocks'] == []
        assert detail['translation']['body_pending'] is True
        assert 'body' not in detail['translation']
        assert 'blocks' not in detail['translation']
        assert detail['image']['url'] == cover_rel
        assert (out / cover_rel).read_bytes() == (version if replaced == 'cover' else original)
        assert not (out / figure_rel).exists()

        search = read(data / 'search-index.json')
        assert search['publication_id'] == read(data / 'meta.json')['publication_id']
        entry, = search['entries']
        assert entry['id'] == item['id']
        assert entry['image']['url'] == cover_rel
        for public_json in data.rglob('*.json'):
            contents = public_json.read_text(encoding='utf-8')
            for private in (str(cover), str(figure), '"image_local"', '"local"',
                            '旧版正文译文', '旧版正文图注', 'Old source caption'):
                assert private not in contents, public_json

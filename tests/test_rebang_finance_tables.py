import json
from copy import deepcopy
from importlib import import_module

import pytest

from rebang.chinese_news import public_item, site_item
from rebang.contract import validate_item
from rebang.extract import apply_extraction, extract_html
from rebang.site.builder import build
from tests.rebang_site_testdata import NOW, envelope, news


URL = 'https://chattymoney.com/synthetic-table'
LEAD = '这是用于离线验证的合成财经正文，介绍表格中的数据来源和计算方式。' * 20
TABLE = '''<figure class="wp-block-table"><table>
<caption>合成持仓</caption>
<thead><tr><th>项目</th><th>金额（新台币）</th><th>备注</th></tr></thead>
<tbody><tr><th scope="row">现金</th><td>NT$ 1,200 元</td><td></td></tr>
<tr><th>基金</th><td>−400 元</td><td>待结算</td></tr></tbody>
</table><figcaption>注：四舍五入。</figcaption></figure>'''
TAIL = '表后正文说明了这些数据的适用条件。'


def article(table=TABLE, url=URL, source='chattymoney'):
    item = news(source, 'finance', 1, url=url, title='合成财经报道', summary='合成摘要。')
    item.update(extract_html(f'<article><p>{LEAD}</p>{table}<p>{TAIL}</p></article>', url),
                web_body_source='article')
    return item


def metadata(item):
    return [b['table'] for b in item['blocks'] if 'table' in b]


def test_verified_native_table_preserves_cells_and_body_order():
    item = article()
    assert [b['type'] for b in item['blocks']] == ['p', 'pre', 'p']
    [table] = metadata(item)
    assert table == {
        'caption': '合成持仓', 'columns': ['项目', '金额（新台币）', '备注'],
        'rows': [[{'text': '现金', 'header': True}, {'text': 'NT$ 1,200 元', 'header': False},
                  {'text': '', 'header': False}],
                 [{'text': '基金', 'header': True}, {'text': '−400 元', 'header': False},
                  {'text': '待结算', 'header': False}]],
        'note': '注：四舍五入。',
    }
    assert item['body'].startswith(LEAD) and item['body'].endswith(TAIL)
    assert not validate_item(item)
    assert metadata(site_item(item)) == metadata(public_item(item)) == [table]


def test_simple_footer_and_caption_follow_rows_in_source_order():
    html = TABLE.replace('<th scope="row">', '<th scope="row" class="row-header">').replace(
        '</table>', '<tfoot><tr><td colspan="3">資料來源：合成資料。</td></tr></tfoot></table>')
    item = article(html)
    table, = metadata(site_item(item))
    assert table['rows'][0][0] == {'text': '现金', 'header': True}
    assert table['note'] == '資料來源：合成資料。\n注：四舍五入。'
    assert item['body'].index('待结算') < item['body'].index(table['note']) < item['body'].index(TAIL)


@pytest.mark.parametrize('variant', ['colspan', 'ragged', 'other-source', 'language', 'unverified', 'tampered', 'over-limit'])
def test_unsupported_table_metadata_does_not_replace_complete_text(variant, tmp_path, monkeypatch):
    table = TABLE
    if variant == 'colspan':
        table = table.replace('<td></td>', '<td colspan="2"></td>')
    if variant == 'ragged':
        table = table.replace('<td></td>', '')
    if variant == 'over-limit':
        table = table.replace('待结算', '待' * 301)
    if variant == 'language':
        table = table.replace('待结算', 'The numbers are artificially inflated.')
    if variant == 'other-source':
        item = article(table, 'https://example.test/finance', 'net-interest')
    else:
        item = article(table)
    if variant == 'unverified':
        item['web_body_source'] = 'unverified_article'
        assert site_item(item) is public_item(item) is None
        return
    if variant == 'tampered':
        metadata(item)[0]['rows'][0][1]['text'] = '999 元'
        assert validate_item(item)
    before = deepcopy(item)
    site = site_item(item)
    assert item == before
    if site:
        assert not metadata(site)
        assert site['body'] == item['body']
        assert 'NT$ 1,200 元' in site['body'] and '注：四舍五入。' in site['body']
    else:
        assert variant == 'language'
    if variant == 'tampered':
        inbox = tmp_path / 'in'
        inbox.mkdir()
        (inbox / 'ingest.json').write_text(json.dumps(envelope([item])), encoding='utf-8')
        out = tmp_path / 'out'
        monkeypatch.setattr(import_module('rebang.archive.build'), 'DEFAULT_ARCHIVE_DIR', tmp_path / 'archive')
        build(out, inbox, now=NOW, web_dir=None, hot_archive_dir=None, brief_archive_dir=None)
        data = out / 'data'
        index = json.loads((data / 'id-index.json').read_text(encoding='utf-8'))
        published, = json.loads((data / index[item['id']]).read_text(encoding='utf-8'))['items']
        assert published['body'] == item['body'] and not metadata(published)


def test_finance_extraction_checks_paid_page_and_reuses_verified_cache(tmp_path):
    item = news('chattymoney', 'finance', 1, url=URL, title='合成财经报道', summary='合成摘要。')
    options = dict(now=NOW, require_full_sources={'chattymoney'})
    paid = f'<article><p>{LEAD}</p>{TABLE}<div class="paywall">付费后继续阅读</div></article>'
    blocked = item.copy()
    apply_extraction([blocked], tmp_path / 'paid', fetch=True, http_get=lambda *_: paid, **options)
    assert blocked['web_body_source'] == 'paid_preview'
    assert site_item(blocked) is public_item(blocked) is None

    ready = item.copy()
    html = f'<article><p>{LEAD}</p>{TABLE}<p>{TAIL}</p></article>'
    apply_extraction([ready], tmp_path / 'open', fetch=True, http_get=lambda *_: html, **options)
    cached = item.copy()
    report = apply_extraction([cached], tmp_path / 'open', **options)
    assert report['from_cache'] == 1 and cached == ready
    assert metadata(site_item(cached)) == metadata(ready)

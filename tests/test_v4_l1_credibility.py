"""v4.0 L1 credibility, quota, deep rhythm-read pagination, and four-state tests (F1-F4)."""
from __future__ import annotations

import copy
import json
from collections import Counter
from datetime import datetime
from importlib import import_module
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

from rebang.contract import schema
from rebang.site.builder import PAGE_SIZE, blogger_rhythm, build

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / 'tests' / 'fixtures' / 'rebang' / 'v4_synthetic'


@pytest.fixture(autouse=True)
def isolate_archive(tmp_path, monkeypatch):
    archive = import_module('rebang.archive.build')
    monkeypatch.setattr(archive, 'DEFAULT_ARCHIVE_DIR', tmp_path / 'private-archive')


def _load(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding='utf-8'))


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def _build_from_envelopes(tmp_path: Path, envelopes: list[tuple[str, dict]], now: datetime,
                          *, brief_dir: Path | None = None) -> Path:
    in_dir = tmp_path / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    for fname, payload in envelopes:
        (in_dir / fname).write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    out = tmp_path / 'site'
    build(
        out,
        in_dir,
        now=now,
        hot_archive_dir=tmp_path / 'hot-archive',
        brief_archive_dir=brief_dir or (tmp_path / 'brief-archive'),
    )
    return out


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding='utf-8'))


def _channel_feed_items(site: Path, slug: str) -> list[dict]:
    p1 = _read_json(site / 'data' / 'channel' / slug / 'page-1.json')
    out = list(p1['items'])
    for n in range(2, p1['pages'] + 1):
        out.extend(_read_json(site / 'data' / 'channel' / slug / f'page-{n}.json')['items'])
    return out


def test_f1_time_kind_binary_and_stale_unverified_cannot_hijack_lead(tmp_path):
    f1 = _load('f1_stale_unverified_time.json')
    now = _parse_iso(f1['now'])
    site = _build_from_envelopes(tmp_path, [('f1.json', f1['envelope'])], now)

    all_news = {}
    for slug in ('tools', 'tech-ai'):
        for item in _channel_feed_items(site, slug):
            all_news[item['id']] = item

    expected = f1['expected']
    allowed = set(expected['allowed_time_kinds'])
    assert allowed == {'published', 'first_seen'}
    for item_id, exp in expected['items'].items():
        assert item_id in all_news
        tk = all_news[item_id].get('time_kind')
        assert tk in allowed
        assert tk not in expected['forbidden_time_kinds']
        assert tk == exp['time_kind'], f'{item_id}: got {tk!r}, expected {exp["time_kind"]!r}'
        assert 'published_at_verified' not in all_news[item_id]

    for rule in expected['ordering_constraints']:
        ordered_ids = [item['id'] for item in _channel_feed_items(site, rule['channel'])]
        assert ordered_ids.index(rule['higher_id']) < ordered_ids.index(rule['lower_id'])


def test_f2_page1_source_cap_and_curated_14d_guarantee(tmp_path):
    f2 = _load('f2_source_cap_and_curated.json')
    now = _parse_iso(f2['now'])
    site = _build_from_envelopes(tmp_path, [('f2.json', f2['envelope'])], now)

    p1 = _read_json(site / 'data' / 'channel' / 'finance' / 'page-1.json')
    p2 = _read_json(site / 'data' / 'channel' / 'finance' / 'page-2.json')
    exp = f2['expected']

    assert p1['total'] == exp['total_items'] == 57
    assert p1['pages'] == 2
    assert p1['has_more'] is True
    assert p2['has_more'] is False
    assert len(p1['items']) == exp['page1_size'] == 30
    assert len(p2['items']) == exp['page2_size'] == 27

    p1_counts = Counter(item['source_id'] for item in p1['items'])
    p2_counts = Counter(item['source_id'] for item in p2['items'])
    assert max(p1_counts.values()) <= exp['max_count_per_source_on_page1'] == 6
    assert p1_counts['wallstreetcn'] == exp['wallstreetcn_on_page1'] == 6
    assert p2_counts['wallstreetcn'] == exp['wallstreetcn_on_page2'] == 23

    p1_ids = {item['id'] for item in p1['items']}
    p2_ids = {item['id'] for item in p2['items']}
    assert len(p1_ids | p2_ids) == 57 and not (p1_ids & p2_ids)
    for cid in exp['curated_guaranteed_on_page1_ids']:
        assert cid in p1_ids, f'14d curated item {cid} must be guaranteed on page-1'
    for cid in exp['curated_not_guaranteed_ids']:
        assert cid not in p1_ids and cid in p2_ids, f'>14d curated item {cid} must not force onto page-1'


def test_f2_schema_validation_allows_production_defaults_and_boundaries_and_rejects_invalid(tmp_path, monkeypatch):
    f2 = _load('f2_source_cap_and_curated.json')
    # 1. Production channels.json must pass untouched.
    schema._load.cache_clear()
    prod_cfg = schema.load_channels()
    assert len(prod_cfg['channels']) == 5

    monkeypatch.setattr(schema, 'HERE', tmp_path)

    def load_cfg(cfg):
        schema._load.cache_clear()
        (tmp_path / 'channels.json').write_text(json.dumps(cfg, ensure_ascii=False), encoding='utf-8')
        return schema.load_channels()

    try:
        # 2. Production defaults (omitting optional L1 keys) must pass.
        default_cfg = {
            'channels': [{
                'slug': 'finance',
                'name': '财经',
                'order': 1,
                'sources': [{'id': 'src-default', 'name': 'Default', 'type': 'feed', 'url': 'https://example.test/rss'}],
            }],
            'excluded_sources': [],
        }
        assert load_cfg(default_cfg)['channels'][0]['slug'] == 'finance'

        # 3. Valid channel & source boundary fields from F2 must all pass.
        for ch_fields in f2['schema_validation_cases']['valid_channel_fields']:
            for src_fields in f2['schema_validation_cases']['valid_source_fields']:
                cfg = copy.deepcopy(default_cfg)
                cfg['channels'][0].update(ch_fields)
                cfg['channels'][0]['sources'][0].update(src_fields)
                loaded = load_cfg(cfg)
                assert loaded['channels'][0]['page1_source_cap'] == ch_fields['page1_source_cap']
                assert loaded['channels'][0]['sources'][0]['curated'] is src_fields['curated']

        # 4. Invalid channel fields / typos must be rejected with ContractError.
        for bad in f2['schema_validation_cases']['invalid_channel_fields']:
            cfg = copy.deepcopy(default_cfg)
            cfg['channels'][0][bad['field']] = bad['value']
            with pytest.raises(schema.ContractError):
                load_cfg(cfg)

        # 5. Invalid source fields / typos must be rejected with ContractError.
        for bad in f2['schema_validation_cases']['invalid_source_fields']:
            cfg = copy.deepcopy(default_cfg)
            cfg['channels'][0]['sources'][0][bad['field']] = bad['value']
            with pytest.raises(schema.ContractError):
                load_cfg(cfg)
    finally:
        schema._load.cache_clear()


def test_f3_rhythm_read_independent_pagination_and_800_801_boundaries(tmp_path):
    f3 = _load('f3_rhythm_read_boundaries.json')
    now = _parse_iso(f3['now'])
    site = _build_from_envelopes(tmp_path, [('f3.json', f3['envelope'])], now)

    bloggers = _read_json(site / 'data' / 'bloggers.json')
    assert bloggers['rhythm_read'] == {'total': 31, 'pages': 2}
    # v4 L2a: bloggers.json empties redundant inline items while keeping platforms[].
    assert bloggers['items'] == []

    rr_p1 = _read_json(site / 'data' / 'blogger' / 'rhythm-read' / 'all' / 'page-1.json')
    rr_p2 = _read_json(site / 'data' / 'blogger' / 'rhythm-read' / 'all' / 'page-2.json')
    assert rr_p1['platform'] == 'rhythm-read' and rr_p1['key'] == 'all'
    assert (rr_p1['page'], rr_p1['pages'], rr_p1['total'], rr_p1['has_more']) == (1, 2, 31, True)
    assert (rr_p2['page'], rr_p2['pages'], rr_p2['total'], rr_p2['has_more']) == (2, 2, 31, False)
    assert len(rr_p1['items']) == PAGE_SIZE == 30
    assert len(rr_p2['items']) == 1
    assert rr_p2['items'][0]['id'] == f3['expected']['page2_deep_item_id']

    # Verify id-index.json is NEVER polluted by rhythm-read pagination.
    id_index = _read_json(site / 'data' / 'id-index.json')
    assert all('rhythm-read' not in rel for rel in id_index.values())

    # Verify single-point builder list_meta.rhythm on every single post.
    seen_rhythm = {}
    for plat_id in ('x', 'telegram', 'weibo', 'wechat', 'blog', 'jike', 'youtube'):
        p1_path = site / 'data' / 'blogger' / plat_id / 'all' / 'page-1.json'
        if not p1_path.is_file():
            continue
        p1 = _read_json(p1_path)
        for n in range(1, p1['pages'] + 1):
            page = _read_json(site / 'data' / 'blogger' / plat_id / 'all' / f'page-{n}.json')
            for post in page['items']:
                seen_rhythm[post['id']] = post['list_meta']['rhythm']
                assert post['list_meta']['rhythm'] == blogger_rhythm(post)
    assert seen_rhythm == f3['expected']['rhythm_by_id']
    assert seen_rhythm['x-simonw:f3-quick-800'] == 'quick'
    assert seen_rhythm['x-karpathy:f3-read-801'] == 'read'
    assert seen_rhythm['tnews365:f3-read-801'] == 'read'


def test_l1_browser_end_to_end_f1_f2_f3_f4_four_states_and_network_guard(tmp_path):
    f1 = _load('f1_stale_unverified_time.json')
    f2 = _load('f2_source_cap_and_curated.json')
    f3 = _load('f3_rhythm_read_boundaries.json')
    f4 = _load('f4_brief_four_states.json')
    now = _parse_iso(f1['now'])

    brief_dir = tmp_path / 'brief-archive'
    brief_dir.mkdir(parents=True, exist_ok=True)
    (brief_dir / '2026-12-22.json').write_text(json.dumps(f4['brief_doc'], ensure_ascii=False), encoding='utf-8')

    site = _build_from_envelopes(
        tmp_path,
        [
            ('01-f1.json', f1['envelope']),
            ('02-f2.json', f2['envelope']),
            ('03-f3.json', f3['envelope']),
            ('04-f4.json', f4['items_envelope']),
        ],
        now,
        brief_dir=brief_dir,
    )
    # Write F4 brief index & doc directly into built site data so browser brief view loads exact F4 fixture.
    (site / 'data' / 'brief').mkdir(parents=True, exist_ok=True)
    (site / 'data' / 'brief' / 'index.json').write_text(json.dumps(f4['brief_index'], ensure_ascii=False), encoding='utf-8')
    (site / 'data' / 'brief' / '2026-12-22.json').write_text(json.dumps(f4['brief_doc'], ensure_ascii=False), encoding='utf-8')

    def make_router(fail_index: dict):
        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                route.abort()
                return
            rel = url.path.lstrip('/') or 'index.html'
            if fail_index.get('id_index') and rel == 'data/id-index.json':
                route.fulfill(status=503, body='Service Unavailable')
                return
            if fail_index.get('search_index') and rel == 'data/search-index.json':
                route.fulfill(status=503, body='Service Unavailable')
                return
            path = site / rel
            if path.is_file():
                route.fulfill(path=str(path))
            else:
                route.fulfill(status=404, body='not found')
        return serve

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            # --- 1) Desktop check: F1 header「站点更新」+「收录」, F3 混合精读 30/31 翻页 +「已加载的精读」, F4 简报四态 ---
            ctx = browser.new_context(viewport={'width': 1440, 'height': 900})
            page = ctx.new_page()
            fail_flags = {'id_index': False, 'search_index': False}
            page.route('**/*', make_router(fail_flags))
            page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
            page.locator('#sgChMeta').wait_for()
            assert '站点更新' in page.locator('#sgChMeta').inner_text()
            assert '数据更新' not in page.locator('#sgChMeta').inner_text()

            # Switch to tech-ai and verify F1 ordering + 「收录」 label on unverified stale item.
            page.locator('#navChannelTree [data-nav-ch="tech-ai"]').click()
            page.locator('#channelRoot [data-id="meituan-tech:f1-stale-unverified"]').wait_for()
            stale_when = page.locator('#channelRoot [data-id="meituan-tech:f1-stale-unverified"] .when').inner_text()
            verified_when = page.locator('#channelRoot [data-id="meituan-tech:f1-verified-peer"] .when').inner_text()
            assert stale_when.startswith('收录 ')
            assert not verified_when.startswith('收录 ')

            # Switch to Blogger -> 精读 tab: consumes rhythm-read/all/page-1.json & page-2.json (31 items total).
            rhythm_requests = []
            page.on('request', lambda req: rhythm_requests.append(req.url) if 'rhythm-read' in req.url else None)
            page.locator('[data-desk-view="blogger"]').click()
            page.locator('#blRhythmTabs [data-rhythm="read"]').click()
            page.locator('#blQueueBar').wait_for(state='visible')
            assert '已加载的精读' in page.locator('#blQueueBar').inner_text()
            assert '今日队列' not in page.locator('#blQueueBar').inner_text()
            assert any('blogger/rhythm-read/all/page-1.json' in u for u in rhythm_requests)

            # Trigger loading page-2 of rhythm-read and assert 31st deep-page X long post is reachable!
            page.evaluate("""() => {
                const sub = document.querySelector('#blSub') || document.querySelector('#view-blogger .sub');
                sub.scrollTop = sub.scrollHeight;
                sub.dispatchEvent(new Event('scroll'));
            }""")
            page.locator(f'#blRows article[data-id="{f3["expected"]["page2_deep_item_id"]}"]').wait_for(timeout=5000)
            assert any('blogger/rhythm-read/all/page-2.json' in u for u in rhythm_requests)

            # Open Brief view and verify BOTH blogger rows AND channel rows display unified four-state copy.
            page.locator('[data-desk-view="brief"]').click()
            page.locator('#briefGroups .brief-card').first.wait_for()
            assert page.locator('[data-brief-item="blog-ruanyifeng:f4-in-site-1"] [data-brief-state="in_site"]').inner_text() == '站内读'
            assert page.locator('[data-brief-item="blog-codingnow:f4-preview-1"] [data-brief-state="preview_only"]').inner_text() == '仅预览 · 去原文'
            assert page.locator('[data-brief-item="x-karpathy:f4-off-shelf-1"] [data-brief-state="off_shelf"]').inner_text() == '本期已下架 · 打开原文'
            assert page.locator('[data-brief-item="bbc-zh:f4-in-site-1"] [data-brief-state="in_site"]').inner_text() == '站内读'
            assert page.locator('[data-brief-item="cna-world:f4-off-shelf-1"] [data-brief-state="off_shelf"]').inner_text() == '本期已下架 · 打开原文'
            ctx.close()

            # --- 2) Network-error isolation (mobile 390x844): Brief / Favorites / Recent NEVER misclassify 503 as off-shelf ---
            mctx = browser.new_context(viewport={'width': 390, 'height': 844})
            mpage = mctx.new_page()
            mfail = {'id_index': True, 'search_index': True}
            mpage.route('**/*', make_router(mfail))
            mpage.add_init_script("""
                localStorage.setItem('rebang.favorites.v1', JSON.stringify({
                    version: 1,
                    items: [{
                        id: 'wallstreetcn:f2-wscn-29',
                        kind: 'news',
                        title: '合成快讯第 29 条：市场盘中流动性动态追踪',
                        url: 'https://example.test/finance/wallstreetcn/f2-29',
                        source_name: '华尔街见闻'
                    }]
                }));
                localStorage.setItem('rebang_recent_v1', JSON.stringify([{
                    id: 'bbc-zh:f4-in-site-1',
                    kind: 'news',
                    title: '合成测试：在架频道要闻',
                    source_id: 'bbc-zh',
                    source_name: 'BBC 中文',
                    url: 'https://example.test/current/bbc-zh/f4-in-site-1',
                    viewed_at: Date.parse('2026-12-22T09:00:00+08:00')
                }]));
            """)
            mpage.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
            mpage.locator('#sgChMeta').wait_for()

            # Brief under 503 id-index -> 暂时没连上 · 重试 (never 本期已下架)
            mpage.locator('.tabbar [data-view="brief"]').click()
            mpage.locator('#briefGroups .brief-card').first.wait_for()
            assert mpage.locator('[data-brief-item="bbc-zh:f4-in-site-1"] [data-brief-state="network_error"]').inner_text() == '暂时没连上 · 重试'
            assert mpage.locator('[data-brief-state="off_shelf"]').count() == 0

            # Favorites under 503 id-index -> 暂时没连上 · 重试 (never 本期已下架)
            mpage.locator('.tabbar [data-view="favorites"]').click()
            fav_row = mpage.locator('[data-favorites-list] [data-item-id="wallstreetcn:f2-wscn-29"]')
            fav_row.locator('[data-fav-state-copy]').get_by_text('暂时没连上 · 重试').wait_for()
            assert fav_row.get_attribute('data-item-state') == 'network_error'

            # Restore network & retry favorite -> recovers to 站内读!
            mfail['id_index'] = False
            fav_row.locator('[data-retry-favorite]').click()
            mpage.locator('[data-favorites-list] [data-item-id="wallstreetcn:f2-wscn-29"][data-item-state="in_site"]').wait_for()
            assert '站内读' in mpage.locator('[data-favorites-list] [data-item-id="wallstreetcn:f2-wscn-29"]').inner_text()

            # Recent viewed under 503 search-index -> 暂时没连上 · 重试 (never 本期已下架), retry recovers to 站内读!
            mpage.locator('#btnSearch').click()
            rec_row = mpage.locator('[data-recent-row="bbc-zh:f4-in-site-1"]')
            rec_row.wait_for()
            mpage.wait_for_function(
                "document.querySelector('[data-recent-row=\"bbc-zh:f4-in-site-1\"]')?.getAttribute('data-item-state') === 'network_error'"
            )
            assert rec_row.locator('[data-recent-retry]').inner_text() == '暂时没连上 · 重试'
            assert rec_row.locator('[data-recent-archived-tag]:visible').count() == 0
            mfail['search_index'] = False
            rec_row.locator('[data-recent-retry]').click()
            mpage.wait_for_function(
                "document.querySelector('[data-recent-row=\"bbc-zh:f4-in-site-1\"]')?.getAttribute('data-item-state') === 'in_site'"
            )
            assert rec_row.locator('[data-recent-live-tag]').is_visible()
            assert rec_row.locator('[data-recent-live-tag]').inner_text() == '站内读'
            mctx.close()
        finally:
            browser.close()

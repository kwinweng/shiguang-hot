"""v4.0 L2a bloggers.json slimming, id-index cleanup, and zero-regression avatar/navigation tests."""
from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from importlib import import_module
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

from rebang.contract import schema
from rebang.site.builder import BLOGGER_PREVIEW, build

CST = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 22, 18, 0, tzinfo=CST)

# Tiny valid 1x1 PNG so avatar images decode cleanly in Chromium without network access.
TINY_PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO7+X8wAAAAASUVORK5CYII='
)


@pytest.fixture(autouse=True)
def isolate_archive(tmp_path, monkeypatch):
    archive = import_module('rebang.archive.build')
    monkeypatch.setattr(archive, 'DEFAULT_ARCHIVE_DIR', tmp_path / 'private-archive')


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding='utf-8'))


def _build_synthetic_l2a_site(tmp_path: Path) -> tuple[Path, list[dict], dict[str, str]]:
    """Build a multi-platform synthetic site with 84 blogger posts across 7 platforms + 1 channel item + 1 brief."""
    bloggers_cfg = schema.load_bloggers()['platforms']
    by_plat = {p['id']: p['accounts'] for p in bloggers_cfg}

    # Pick real configured handles from contract/bloggers.json across all 7 platforms so schema & builder accept them.
    picked: list[tuple[str, dict, str, str]] = [
        ('x', by_plat['x'][0], 'Andrej Karpathy Real', 'https://rebang.test/avatars/karpathy.png'),
        ('x', by_plat['x'][1], 'Simon Willison Real', 'https://rebang.test/avatars/simonw.png'),
        ('blog', by_plat['blog'][0], 'Ruan YiFeng Real', 'https://rebang.test/avatars/ruanyf.png'),
        ('telegram', by_plat['telegram'][0], 'TG Tech Channel Real', 'https://rebang.test/avatars/tnews365.png'),
        ('weibo', by_plat['weibo'][0], 'Weibo Analyst Real', 'https://rebang.test/avatars/weibo_a.png'),
        ('jike', by_plat['jike'][0], 'Jike Maker Real', 'https://rebang.test/avatars/jike_a.png'),
        ('youtube', by_plat['youtube'][0], 'YT Creator Real', 'https://rebang.test/avatars/yt_a.png'),
    ]
    tg_handle = by_plat['telegram'][0]['handle']
    tg_bio = '科技新闻与热点聚合频道简介'

    posts: list[dict] = []
    idx = 0
    for plat_id, acc, display_name, av_url in picked:
        handle = acc['handle']
        src_id = handle if plat_id == 'telegram' else f'{plat_id}-{handle}'
        # 12 posts per account (84 total). Keep first X & Telegram posts short (<=200 chars -> quick rhythm)
        # and remaining posts full-length (~2.2K chars / ~6.5KB UTF-8) to mirror real multi-platform build payload.
        for n in range(12):
            idx += 1
            ts = (NOW - timedelta(minutes=idx * 7)).isoformat()
            is_quick_sample = n == 0 and plat_id in ('x', 'telegram')
            if is_quick_sample:
                paragraph = f'L2A_BODY_MARKER_{plat_id}_{n + 1} 快刷短帖示例，用于验证默认博主快刷流可见并可点进主页。'
                blocks = [{'type': 'p', 'text': paragraph}]
            else:
                paragraph = (
                    f'L2A_BODY_MARKER_{plat_id}_{n + 1} [{plat_id}/{handle}#{n}] 合成长正文段落，验证 L2a 减重门禁。'
                    + (' 工程细节与评测记录：吞吐、延迟、内存占用、缓存命中率与一键回滚设计。' * 75)
                )
                blocks = [
                    {'type': 'p', 'text': paragraph[:360]},
                    {'type': 'p', 'text': paragraph[360:1100]},
                ]
            item_id = f'{src_id}:l2a-{n + 1}'
            post = {
                'id': item_id,
                'kind': 'post',
                'source_id': src_id,
                'source_name': display_name,
                'channel': None,
                'title': f'{display_name} 合成帖子 #{n + 1}',
                'summary': f'{display_name} 摘要 #{n + 1}：L2A_SEARCH_TOKEN_{plat_id}_{n + 1}',
                'body': paragraph,
                'body_blocks': blocks,
                'url': f'https://example.test/{plat_id}/{handle}/{n + 1}',
                'published_at': ts,
                'published_at_verified': True,
                'fetched_at': NOW.isoformat(),
                'lang': 'zh',
                'blogger': {
                    'platform': plat_id,
                    'handle': handle,
                    'display_name': display_name,
                    'avatar': av_url,
                },
            }
            if plat_id == 'youtube':
                post['video'] = {'id': f'vid{n:08d}', 'duration': 640, 'thumbnail': av_url}
            posts.append(post)

    # Also include 1 valid channel news item so home channel renders normally.
    news_item = {
        'id': 'wallstreetcn:l2a-home-1',
        'kind': 'news',
        'source_id': 'wallstreetcn',
        'source_name': '华尔街见闻',
        'channel': 'finance',
        'title': 'L2a 合成财经要闻',
        'summary': '频道首页占位要闻，验证频道区与博主区隔离。',
        'body': '频道首页占位正文。',
        'url': 'https://example.test/finance/l2a-home-1',
        'published_at': (NOW - timedelta(minutes=5)).isoformat(),
        'published_at_verified': True,
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
    }

    plat_accounts: dict[str, list[dict]] = {}
    for plat_id, acc, *_ in picked:
        plat_accounts.setdefault(plat_id, []).append(
            {'handle': acc['handle'], 'status': 'ok', 'last_ok_at': NOW.isoformat()}
        )

    in_dir = tmp_path / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    envelope = {
        'schema': 'rebang.items/1',
        'producer': 'synthetic-l2a',
        'generated_at': NOW.isoformat(),
        'items': [news_item, *posts],
        'sources': [
            {
                'id': tg_handle,
                'name': 'TG Tech Channel Real',
                'type': 'telegram',
                'status': 'ok',
                'avatar': 'https://rebang.test/avatars/tnews365.png',
                'bio': tg_bio,
                'fetched_at': NOW.isoformat(),
            }
        ],
        'platforms': [
            {
                'id': plat_id,
                'status': 'ok',
                'connected': True,
                'accounts': acc_list,
            }
            for plat_id, acc_list in plat_accounts.items()
        ],
    }
    assert schema.validate_items_envelope(envelope) == [], schema.validate_items_envelope(envelope)
    (in_dir / 'bloggers.json').write_text(json.dumps(envelope, ensure_ascii=False), encoding='utf-8')

    # Write a brief doc referencing our first X post & first Blog post (so briefFaceHTML tests platforms[] lookup).
    x_first = next(p for p in posts if p['blogger']['platform'] == 'x')
    blog_first = next(p for p in posts if p['blogger']['platform'] == 'blog')
    tg_first = next(p for p in posts if p['blogger']['platform'] == 'telegram')
    brief_dir = tmp_path / 'brief-archive'
    brief_dir.mkdir(parents=True, exist_ok=True)
    brief_doc = {
        'schema': 'rebang.brief/1',
        'date': '2026-12-22',
        'timezone': 'Asia/Shanghai',
        'generated_at': NOW.isoformat(),
        'model': 'synthetic',
        'read_minutes': 2,
        'short_lead': 'L2a 合成简报：验证 bloggers.items=[] 时仍展示真实头像。',
        'overview': 'L2a 合成简报：验证 bloggers.items=[] 时简报仍从 platforms[] 拿到真实头像与昵称。',
        'groups': [
            {
                'id': 'ai',
                'name': 'AI 与工程',
                'items': [
                    {
                        'item_id': x_first['id'],
                        'source_type': 'blogger',
                        'author': x_first['blogger']['handle'],  # raw handle to verify display_name upgrade
                        'platform': '推特',
                        'platform_id': 'x',
                        'published_at': x_first['published_at'],
                        'title_zh': '简报里的推特精选',
                        'summary_zh': '测试简报卡片在 bloggers.items=[] 时展示真实头像。',
                        'url': x_first['url'],
                    },
                    {
                        'item_id': blog_first['id'],
                        'source_type': 'blogger',
                        'author': blog_first['blogger']['display_name'],
                        'platform': '博客',
                        'platform_id': 'blog',
                        'published_at': blog_first['published_at'],
                        'title_zh': '简报里的博客精选',
                        'summary_zh': '测试博客卡片真实头像渲染。',
                        'url': blog_first['url'],
                    },
                ],
            }
        ],
        'channels': [
            {
                'channel': 'finance',
                'channel_name': '财经',
                'item_id': news_item['id'],
                'title_zh': news_item['title'],
                'summary_zh': '频道要闻占位。',
                'url': news_item['url'],
            }
        ],
    }
    brief_index = {
        'schema': 'rebang.brief-index/1',
        'timezone': 'Asia/Shanghai',
        'today': '2026-12-22',
        'latest_date': '2026-12-22',
        'degraded': False,
        'dates': [
            {
                'date': '2026-12-22',
                'has_data': True,
                'generated_at': NOW.isoformat(),
                'short_lead': 'L2a 合成简报导语。',
                'blogger_count': 2,
                'channel_count': 1,
                'read_minutes': 2,
            }
        ],
        'latest': {
            'date': '2026-12-22',
            'generated_at': NOW.isoformat(),
            'short_lead': 'L2a 合成简报导语。',
            'blogger_count': 2,
            'channel_count': 1,
            'read_minutes': 2,
        },
    }
    (brief_dir / '2026-12-22.json').write_text(json.dumps(brief_doc, ensure_ascii=False), encoding='utf-8')

    out = tmp_path / 'site'
    build(
        out,
        in_dir,
        now=NOW,
        hot_archive_dir=tmp_path / 'hot-archive',
        brief_archive_dir=brief_dir,
    )
    # Write deterministic brief index/doc into site data for browser tests.
    (out / 'data' / 'brief').mkdir(parents=True, exist_ok=True)
    (out / 'data' / 'brief' / 'index.json').write_text(json.dumps(brief_index, ensure_ascii=False), encoding='utf-8')
    (out / 'data' / 'brief' / '2026-12-22.json').write_text(json.dumps(brief_doc, ensure_ascii=False), encoding='utf-8')

    key_ids = {
        'x_first_id': x_first['id'],
        'x_first_handle': x_first['blogger']['handle'],
        'x_first_display_name': x_first['blogger']['display_name'],
        'tg_first_id': tg_first['id'],
        'tg_first_handle': tg_handle,
        'tg_first_display_name': tg_first['blogger']['display_name'],
        'tg_bio': tg_bio,
        'blog_first_id': blog_first['id'],
        'blog_first_display_name': blog_first['blogger']['display_name'],
        'search_target_id': posts[-1]['id'],
        'search_token': f"L2A_SEARCH_TOKEN_{posts[-1]['blogger']['platform']}_12",
    }
    return out, posts, key_ids


def test_l2a_bloggers_json_size_reduction_ge_95_pct_and_le_64kb(tmp_path):
    site, _posts, _key_ids = _build_synthetic_l2a_site(tmp_path)
    bloggers_path = site / 'data' / 'bloggers.json'
    slim_bytes = bloggers_path.read_bytes()
    bloggers = json.loads(slim_bytes.decode('utf-8'))

    assert bloggers['items'] == []
    assert bloggers['preview'] == 0
    assert len(slim_bytes) <= 64 * 1024, f'bloggers.json too large: {len(slim_bytes)} bytes'

    # Reconstruct exact pre-L2a inline preview payload (mine[:BLOGGER_PREVIEW] union theirs[:BLOGGER_PREVIEW]).
    legacy_items = []
    seen_ids = set()
    for plat in bloggers['platforms']:
        if not plat.get('count'):
            continue
        p1 = _read_json(site / 'data' / 'blogger' / plat['id'] / 'all' / 'page-1.json')
        for item in p1['items'][:BLOGGER_PREVIEW]:
            if item['id'] not in seen_ids:
                seen_ids.add(item['id'])
                legacy_items.append(item)
        for acc in plat.get('accounts', []):
            if not acc.get('total'):
                continue
            acc_p1 = _read_json(site / 'data' / 'blogger' / plat['id'] / acc['key'] / 'page-1.json')
            for item in acc_p1['items'][:BLOGGER_PREVIEW]:
                if item['id'] not in seen_ids:
                    seen_ids.add(item['id'])
                    legacy_items.append(item)
    assert len(legacy_items) == 70
    legacy_payload = {**bloggers, 'preview': BLOGGER_PREVIEW, 'items': legacy_items}
    legacy_bytes = json.dumps(legacy_payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')

    reduction = 1.0 - (len(slim_bytes) / len(legacy_bytes))
    assert reduction >= 0.95, (
        f'Expected bloggers.json size reduction >=95%, got {reduction:.4%} '
        f'(slim={len(slim_bytes)}B vs legacy={len(legacy_bytes)}B)'
    )


def test_l2a_id_index_zero_bloggers_json_and_platforms_metadata_complete(tmp_path):
    site, posts, key_ids = _build_synthetic_l2a_site(tmp_path)
    bloggers = _read_json(site / 'data' / 'bloggers.json')
    id_index = _read_json(site / 'data' / 'id-index.json')

    assert bloggers['items'] == []
    assert 'bloggers.json' not in set(id_index.values())

    # Every blogger post in id-index.json must point to blogger/<platform>/all/page-<n>.json and exist there.
    page_cache: dict[str, set[str]] = {}
    for post in posts:
        pid = post['id']
        plat_id = post['blogger']['platform']
        rel = id_index.get(pid)
        assert isinstance(rel, str), f'missing id-index entry for {pid}'
        assert rel.startswith(f'blogger/{plat_id}/all/page-') and rel.endswith('.json'), f'unexpected ref {rel}'
        if rel not in page_cache:
            page_doc = _read_json(site / 'data' / rel)
            page_cache[rel] = {it['id'] for it in page_doc['items']}
        assert pid in page_cache[rel], f'{pid} not found in {rel}'

    # Verify platforms[].accounts[] preserves avatar, display_name, total, key, status across all active platforms,
    # and preserves bio for Telegram profiles.
    active_checked = 0
    tg_bio_checked = False
    for plat in bloggers['platforms']:
        for acc in plat.get('accounts', []):
            assert 'key' in acc and isinstance(acc['key'], str) and acc['key'].startswith('h-')
            assert 'total' in acc and isinstance(acc['total'], int)
            assert isinstance(acc.get('display_name'), str) and acc['display_name'].strip()
            if acc['total'] > 0:
                active_checked += 1
                assert isinstance(acc.get('avatar'), str) and acc['avatar'].startswith('https://rebang.test/avatars/'), (
                    f"active account {plat['id']}/{acc['handle']} lost avatar: {acc}"
                )
                assert acc.get('status') == 'ok'
                if plat['id'] == 'telegram' and acc['handle'] == key_ids['tg_first_handle']:
                    assert acc.get('bio') == key_ids['tg_bio']
                    tg_bio_checked = True
    assert active_checked == 7
    assert tg_bio_checked is True


@pytest.mark.parametrize('viewport', [
    {'width': 1440, 'height': 900},
    {'width': 390, 'height': 844},
])
def test_l2a_browser_profile_brief_avatars_favorites_search_deeplink(tmp_path, viewport):
    site, _posts, key_ids = _build_synthetic_l2a_site(tmp_path)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            ctx = browser.new_context(viewport=viewport)
            page = ctx.new_page()
            console_errors: list[str] = []
            page_errors: list[str] = []
            page.on('console', lambda m: console_errors.append(m.text) if m.type == 'error' else None)
            page.on('pageerror', lambda e: page_errors.append(str(e)))

            hold_person_pages = {'active': False}
            held_routes = []

            def serve(route):
                url = urlsplit(route.request.url)
                if url.netloc != 'rebang.test':
                    route.abort()
                    return
                if url.path == '/api/fav/v1/auth/status':
                    route.fulfill(json={'authenticated': False})
                    return
                rel = url.path.lstrip('/') or 'index.html'
                if rel.startswith('avatars/') and rel.endswith('.png'):
                    route.fulfill(status=200, content_type='image/png', body=TINY_PNG)
                    return
                if hold_person_pages['active'] and '/h-' in rel and rel.startswith('data/blogger/') and rel.endswith('.json'):
                    held_routes.append(route)
                    return
                target = site / rel
                if target.is_file():
                    route.fulfill(path=str(target))
                else:
                    route.fulfill(status=404, body='not found')

            page.route('**/*', serve)

            # 1. Brief view opened cold (before Blogger tab is ever opened): bloggers.json has items=[],
            #    yet briefFaceHTML + fillFaces must render real <img> avatars and display_name from platforms[].
            page.goto('https://rebang.test/#/brief', wait_until='networkidle')
            page.wait_for_selector('#view-brief.on .brief-card')
            page.wait_for_function(
                "() => document.querySelectorAll('#view-brief .brief-card img.bl-avatar').length >= 2"
            )
            brief_check = page.evaluate("""() => {
              const cards = [...document.querySelectorAll('#view-brief .brief-card')];
              return cards.map(c => {
                const img = c.querySelector('img.bl-avatar');
                return {
                  id: c.dataset.itemId,
                  hasImg: Boolean(img && img.getAttribute('src')?.startsWith('https://rebang.test/avatars/')),
                  hasLetter: Boolean(c.querySelector('.bl-letter')),
                  authorText: (c.querySelector('.author-name')?.textContent || '').trim(),
                };
              });
            }""")
            assert len(brief_check) == 2
            for row in brief_check:
                assert row['hasImg'] is True, f'brief card regressed to missing img avatar: {row}'
                assert row['hasLetter'] is False, f'brief card regressed to letter avatar: {row}'
            by_id = {row['id']: row for row in brief_check}
            assert by_id[key_ids['x_first_id']]['authorText'] == key_ids['x_first_display_name']
            assert by_id[key_ids['blog_first_id']]['authorText'] == key_ids['blog_first_display_name']

            # 2. Blogger profile header while person feed page is STILL pending (not resolved yet):
            #    must display real <img> avatar & display_name (and Telegram bio) from bloggers.json platforms[].
            nav_blogger = page.locator('[data-desk-view="blogger"]:visible, .tabbar button[data-view="blogger"]:visible').first
            nav_blogger.click()
            page.wait_for_selector(f'#view-blogger.on #blRows [data-id="{key_ids["x_first_id"]}"]')
            hold_person_pages['active'] = True
            page.locator(f'#blRows [data-id="{key_ids["x_first_id"]}"] [data-person]').first.click()
            page.wait_for_selector('#blProfile:not([hidden])')
            profile_check = page.evaluate("""() => {
              const prof = document.querySelector('#blProfile');
              const img = prof.querySelector('img.bl-avatar');
              return {
                hasImg: Boolean(img && img.getAttribute('src')?.startsWith('https://rebang.test/avatars/')),
                hasLetter: Boolean(prof.querySelector('.bl-letter')),
                heading: (prof.querySelector('h2')?.textContent || '').trim(),
                rowsLoaded: document.querySelectorAll('#blRows [data-id]').length,
              };
            }""")
            assert profile_check['rowsLoaded'] == 0, 'expected person feed page to still be pending'
            assert profile_check['hasImg'] is True, f'profile header lost real avatar before feed load: {profile_check}'
            assert profile_check['hasLetter'] is False, f'profile header regressed to letter avatar: {profile_check}'
            assert profile_check['heading'] == key_ids['x_first_display_name']
            assert profile_check['heading'] != key_ids['x_first_handle']

            # Also verify Telegram profile bio + real avatar while pending (item:953: switch to Telegram platform).
            page.locator('#blProfile [data-bl-back]').click()
            page.locator('#btnBlFilter').click()
            page.locator('#actSheet.on [data-filter-plat="telegram"]').click()
            page.wait_for_selector(f'#view-blogger.on #blRows [data-id="{key_ids["tg_first_id"]}"]')
            page.locator(f'#blRows [data-id="{key_ids["tg_first_id"]}"] [data-person]').first.click()
            page.wait_for_selector('#blProfile:not([hidden])')
            tg_profile = page.evaluate("""() => {
              const prof = document.querySelector('#blProfile');
              const img = prof.querySelector('img.bl-avatar');
              return {
                hasImg: Boolean(img && img.getAttribute('src')?.startsWith('https://rebang.test/avatars/')),
                hasLetter: Boolean(prof.querySelector('.bl-letter')),
                heading: (prof.querySelector('h2')?.textContent || '').trim(),
                bio: (prof.querySelector('.bl-bio')?.textContent || '').trim(),
                rowsLoaded: document.querySelectorAll('#blRows [data-id]').length,
              };
            }""")
            assert tg_profile['rowsLoaded'] == 0
            assert tg_profile['hasImg'] is True
            assert tg_profile['hasLetter'] is False
            assert tg_profile['heading'] == key_ids['tg_first_display_name']
            assert tg_profile['bio'] == key_ids['tg_bio']

            # Release held person pages and verify feed renders normally.
            hold_person_pages['active'] = False
            for r in held_routes[:]:
                rel = urlsplit(r.request.url).path.lstrip('/')
                r.fulfill(path=str(site / rel))
                held_routes.remove(r)
            page.wait_for_selector('#blRows [data-id]')

            # 3. Direct deep link #/item/<id> on a fresh page (cold cache, resolves via id-index -> blogger/<plat>/all/page-1.json).
            deep_page = ctx.new_page()
            deep_page.on('console', lambda m: console_errors.append(m.text) if m.type == 'error' else None)
            deep_page.on('pageerror', lambda e: page_errors.append(str(e)))
            deep_page.route('**/*', serve)
            deep_page.goto(f'https://rebang.test/#/item/{key_ids["blog_first_id"]}', wait_until='networkidle')
            deep_page.wait_for_selector('#articleView.on')
            assert 'L2A_BODY_MARKER_blog_1' in deep_page.locator('#articleBody').inner_text()

            # 4. Favorite the blogger post, reload cold, open Favorites tab, and re-open the post.
            fav_btn = deep_page.locator('#btnArtFav:visible, #dFav:visible').first
            fav_btn.click()
            deep_page.wait_for_function(
                "() => (document.querySelector('#btnArtFav')?.getAttribute('aria-pressed') === 'true') || "
                "(document.querySelector('#dFav')?.getAttribute('aria-pressed') === 'true')"
            )
            deep_page.goto('https://rebang.test/', wait_until='networkidle')
            nav_fav = deep_page.locator('[data-desk-view="favorites"]:visible, .tabbar button[data-view="favorites"]:visible').first
            nav_fav.click()
            deep_page.wait_for_selector(
                f'#view-favorites.on [data-item-id="{key_ids["blog_first_id"]}"][data-item-state="in_site"]'
            )
            deep_page.locator(
                f'#view-favorites [data-item-id="{key_ids["blog_first_id"]}"][data-item-state="in_site"] h3'
            ).first.click()
            deep_page.wait_for_selector('#articleView.on')
            assert 'L2A_BODY_MARKER_blog_1' in deep_page.locator('#articleBody').inner_text()
            if deep_page.locator('#btnBack').is_visible():
                deep_page.locator('#btnBack').click()
                deep_page.wait_for_function("() => !document.querySelector('#articleView')?.classList.contains('on')")

            # 5. Search for a cold blogger post (never opened before) and open it from search results.
            deep_page.locator('#btnSearch').click()
            deep_page.wait_for_selector('#search-panel.on [data-search-input]')
            deep_page.locator('#search-panel [data-search-input]').fill(key_ids['search_token'])
            deep_page.wait_for_selector(f'#search-panel [data-search-list] [data-item-id="{key_ids["search_target_id"]}"]')
            deep_page.locator(f'#search-panel [data-search-list] [data-item-id="{key_ids["search_target_id"]}"]').first.click()
            deep_page.wait_for_selector('#articleView.on')
            assert 'L2A_BODY_MARKER_youtube_12' in deep_page.locator('#articleBody').inner_text()

            assert not console_errors, f'console errors: {console_errors}'
            assert not page_errors, f'page errors: {page_errors}'
            deep_page.close()
        finally:
            browser.close()

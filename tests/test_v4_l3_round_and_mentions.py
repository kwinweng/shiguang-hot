"""v4.0 L3 deterministic round guide (data/round.json) and cross-side literal mentions tests (F6)."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from importlib import import_module
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

from rebang.brief import BRIEF_SCHEMA, MODEL as BRIEF_MODEL
from rebang.site.builder import build
from rebang.site.cross_mentions import build_cross_mentions, extract_literal_tokens

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = ROOT / 'tests' / 'fixtures' / 'rebang' / 'v4_synthetic' / 'f6_round_and_literal_mentions.json'
CST = timezone(timedelta(hours=8))


@pytest.fixture(autouse=True)
def isolate_archive(tmp_path, monkeypatch):
    archive = import_module('rebang.archive.build')
    monkeypatch.setattr(archive, 'DEFAULT_ARCHIVE_DIR', tmp_path / 'private-archive')


def _load_f6() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding='utf-8'))


def _build_site(tmp_path: Path, envelope: dict, now: datetime, *, brief_doc: dict | None = None, name: str = 'site') -> Path:
    in_dir = tmp_path / f'{name}-in'
    in_dir.mkdir(parents=True, exist_ok=True)
    (in_dir / 'f6.json').write_text(json.dumps(envelope, ensure_ascii=False), encoding='utf-8')
    brief_dir = tmp_path / f'{name}-brief'
    brief_dir.mkdir(parents=True, exist_ok=True)
    if brief_doc is not None:
        (brief_dir / f'{brief_doc["date"]}.json').write_text(json.dumps(brief_doc, ensure_ascii=False), encoding='utf-8')
    out = tmp_path / name
    build(
        out,
        in_dir,
        now=now,
        hot_archive_dir=tmp_path / f'{name}-hot',
        brief_archive_dir=brief_dir,
    )
    return out


def test_f6_round_json_balanced_deterministic_sparse_and_no_same_source_padding(tmp_path):
    f6 = _load_f6()
    now = _parse_iso(f6['now'])

    # 1) Full F6 pool without brief: <=5 items, >=2 distinct channels, >=2 distinct bloggers (distinct platforms), deterministic
    site_a = _build_site(tmp_path, f6['envelope'], now, name='full_a')
    site_b = _build_site(tmp_path, f6['envelope'], now, name='full_b')
    round_a = _read_json(site_a / 'data' / 'round.json')
    round_b = _read_json(site_b / 'data' / 'round.json')
    meta_a = _read_json(site_a / 'data' / 'meta.json')

    assert round_a == round_b, 'round.json must be 100% deterministic across identical rebuilds'
    assert round_a['schema'] == 'rebang.round/1'
    assert round_a['publication_id'] == meta_a['publication_id']
    assert round_a['blogger_revision'] == meta_a['blogger_revision']
    assert round_a['done_label'] == '本轮已看完'
    assert round_a['source'] == 'fallback'

    items = round_a['items']
    assert len(items) == 5
    assert len({it['id'] for it in items}) == 5
    news_rows = [it for it in items if it['kind'] == 'news']
    post_rows = [it for it in items if it['kind'] == 'post']
    assert len({it['channel'] for it in news_rows}) >= 2
    assert len({it['author_key'] for it in post_rows}) >= 2
    assert len({it['platform'] for it in post_rows}) >= 2
    fill_rows = [it for it in items if it['slot'] == 'fill']
    assert len(fill_rows) == 1 and fill_rows[0]['time_kind'] == 'published'

    # 2) Sparse 3-item pool: exact 3 items, zero duplicate IDs
    sparse_ids = set(f6['round_contract']['scenarios'][1]['subset_ids'])
    sparse_env = copy.deepcopy(f6['envelope'])
    sparse_env['items'] = [it for it in sparse_env['items'] if it['id'] in sparse_ids]
    site_sparse = _build_site(tmp_path, sparse_env, now, name='sparse')
    round_sparse = _read_json(site_sparse / 'data' / 'round.json')
    assert len(round_sparse['items']) == 3
    assert {it['id'] for it in round_sparse['items']} == sparse_ids

    # 3) Missing bloggers + single news source with 4 items: honestly returns 1 item, NEVER pads with same source
    single_src_env = copy.deepcopy(f6['envelope'])
    base_news = copy.deepcopy(f6['envelope']['items'][0])
    single_src_env['items'] = [
        {**base_news, 'id': f'kimi-blog:dup-{i}', 'url': f'https://example.test/tools/dup-{i}',
         'title': f'同一来源文章 #{i}', 'published_at': (now - timedelta(minutes=10 * (i + 1))).isoformat()}
        for i in range(4)
    ]
    site_single = _build_site(tmp_path, single_src_env, now, name='single_src')
    round_single = _read_json(site_single / 'data' / 'round.json')
    assert len(round_single['items']) == 1, f'must not pad with same source: {round_single["items"]}'

    # 4) Today's in-shelf brief priority + post-brief fresh published fill slot
    brief_gen = (now - timedelta(hours=2)).isoformat()  # 08:00 CST; F6 items at 09:40/09:45 are post-brief!
    brief_doc = {
        'schema': BRIEF_SCHEMA,
        'date': now.date().isoformat(),
        'timezone': 'Asia/Shanghai',
        'generated_at': brief_gen,
        'model': BRIEF_MODEL,
        'read_minutes': 2,
        'short_lead': '合成简报导语：用于验证 L3 优先取当日简报与简报后新增补位逻辑。',
        'overview': (
            '合成简报第一句：覆盖今日财经与数码频道在架条目，验证本轮导读优先消费当日简报。'
            '合成简报第二句：覆盖博客与公众号两位不同平台博主精选，验证作者与平台均衡。'
            '合成简报第三句：简报后新发布的已核验条目应自动进入第五条补位。'
        ),
        'groups': [
            {
                'id': 'g1',
                'name': '工程',
                'items': [
                    {
                        'item_id': 'blog-simonw:f6-codex-cli-notes',
                        'source_type': 'blogger',
                        'author': 'Simon Willison',
                        'platform': '博客',
                        'platform_id': 'blog',
                        'published_at': '2026-12-22T09:25:00+08:00',
                        'title_zh': '合成笔记：试用 openai/codex-cli 的本地回放模式',
                        'summary_zh': '简报入选博主一。',
                        'url': 'https://example.test/blog/simonw/f6-codex-cli-notes',
                    },
                    {
                        'item_id': 'wechat-MacTalk:f6-eng-essay',
                        'source_type': 'blogger',
                        'author': 'MacTalk（池建强）',
                        'platform': '公众号',
                        'platform_id': 'wechat',
                        'published_at': '2026-12-22T08:40:00+08:00',
                        'title_zh': '合成随笔：把信息流控制在三分钟以内',
                        'summary_zh': '简报入选博主二。',
                        'url': 'https://example.test/wechat/MacTalk/f6-eng-essay',
                    },
                ],
            }
        ],
        'channels': [
            {
                'item_id': 'wallstreetcn:f6-macro-rates',
                'source_type': 'channel',
                'channel': '财经',
                'channel_slug': 'finance',
                'author': '华尔街见闻',
                'source_name': '华尔街见闻',
                'platform': '财经',
                'published_at': '2026-12-22T09:30:00+08:00',
                'title_zh': '合成财经：季度流动性与国债收益率观察',
                'summary_zh': '简报入选频道一。',
                'url': 'https://example.test/finance/f6-macro-rates',
            },
            {
                'item_id': 'ifanr:f6-k320-substring',
                'source_type': 'channel',
                'channel': '数码',
                'channel_slug': 'digital',
                'author': '爱范儿',
                'source_name': '爱范儿',
                'platform': '数码',
                'published_at': '2026-12-22T08:50:00+08:00',
                'title_zh': '合成数码：无线键盘型号 K3.20 续航实测',
                'summary_zh': '简报入选频道二。',
                'url': 'https://example.test/digital/f6-k320-substring',
            },
        ],
    }
    site_brief = _build_site(tmp_path, f6['envelope'], now, brief_doc=brief_doc, name='with_brief')
    round_brief = _read_json(site_brief / 'data' / 'round.json')
    assert round_brief['source'] == 'brief'
    assert round_brief['brief_date'] == now.date().isoformat()
    brief_ids = [it['id'] for it in round_brief['items']]
    assert brief_ids[:4] == [
        'wallstreetcn:f6-macro-rates',
        'ifanr:f6-k320-substring',
        'blog-simonw:f6-codex-cli-notes',
        'wechat-MacTalk:f6-eng-essay',
    ]
    # 5th fill slot must pick the freshest post-brief published item (x-karpathy:f6-k32-review at 09:45)
    assert brief_ids[4] == 'x-karpathy:f6-k32-review'
    assert round_brief['items'][4]['slot'] == 'fill'
    assert round_brief['items'][4]['time_kind'] == 'published'


def test_f6_cross_mentions_literal_matches_broad_rejects_and_author_cap(tmp_path):
    f6 = _load_f6()
    now = _parse_iso(f6['now'])
    site = _build_site(tmp_path, f6['envelope'], now, name='cm')
    cm = _read_json(site / 'data' / 'cross-mentions.json')
    meta = _read_json(site / 'data' / 'meta.json')

    assert cm['schema'] == 'rebang.cross-mentions/1'
    assert cm['publication_id'] == meta['publication_id']
    assert cm['blogger_revision'] == meta['blogger_revision']
    assert cm['label'] == '同样提到'

    by_id = cm['by_id']
    for pair in f6['literal_mention_cases']['positive_pairs']:
        left_ids = [row['id'] for row in by_id.get(pair['left_id'], {}).get('items', [])]
        right_ids = [row['id'] for row in by_id.get(pair['right_id'], {}).get('items', [])]
        assert pair['right_id'] in left_ids, f'{pair["left_id"]} should link {pair["right_id"]} via {pair["token"]}'
        assert pair['left_id'] in right_ids, f'{pair["right_id"]} should link {pair["left_id"]} via {pair["token"]}'

    for pair in f6['literal_mention_cases']['negative_pairs']:
        left_ids = [row['id'] for row in by_id.get(pair['left_id'], {}).get('items', [])]
        right_ids = [row['id'] for row in by_id.get(pair['right_id'], {}).get('items', [])]
        assert pair['right_id'] not in left_ids, f'{pair["reason"]}: unexpected link {pair["left_id"]} -> {pair["right_id"]}'
        assert pair['left_id'] not in right_ids, f'{pair["reason"]}: unexpected link {pair["right_id"]} -> {pair["left_id"]}'

    # Original streams must NEVER be folded or hidden: all 9 F6 items remain in id-index.json
    id_index = _read_json(site / 'data' / 'id-index.json')
    assert {it['id'] for it in f6['envelope']['items']} == set(id_index.keys())

    # Broad words direct guard
    assert extract_literal_tokens('SpaceX OpenAI Apple Google AI LLM GPU Agent 芯片 苹果 v1.0 ui/ux http/1.1') == []

    # Per-item cap <= 5 with 1-per-author priority
    news_one = [{
        'id': 'kimi-blog:cap-news',
        'kind': 'news',
        'channel': 'tools',
        'source_id': 'kimi-blog',
        'source_name': 'Kimi Blog',
        'title': 'K3.2 专项测试',
        'summary': 'K3.2',
        'body': 'K3.2',
        'published_at': now.isoformat(),
    }]
    many_posts = [
        {
            'id': f'x-u{i}:p{j}',
            'kind': 'post',
            'source_id': f'x-u{i}',
            'title': f'u{i} 评价 K3.2 #{j}',
            'summary': '实测 K3.2 推理吞吐',
            'body': '实测 K3.2 推理吞吐',
            'published_at': (now - timedelta(minutes=i * 10 + j)).isoformat(),
            'blogger': {'platform': 'x', 'handle': f'u{i}', 'display_name': f'作者{i}'},
        }
        for i in range(6)
        for j in range(2)
    ]
    cap_cm = build_cross_mentions(news_one, many_posts, stamp={'built_at': now.isoformat(), 'blogger_revision': 'r'}, publication={'publication_id': 'p'})
    linked = cap_cm['by_id']['kimi-blog:cap-news']['items']
    assert len(linked) == 5
    assert len({row['source'] for row in linked}) == 5, 'must prefer 1 item per distinct author first'


@pytest.mark.parametrize('viewport,touch', [
    ({'width': 1440, 'height': 900}, False),
    ({'width': 820, 'height': 1180}, False),
    ({'width': 844, 'height': 390}, True),
    ({'width': 390, 'height': 844}, True),
])
@pytest.mark.parametrize('scheme', ['light', 'dark'])
def test_l3_browser_4_viewports_round_guide_cross_mentions_and_return_stack(tmp_path, viewport, touch, scheme):
    f6 = _load_f6()
    now = _parse_iso(f6['now'])
    # Make kimi-blog:f6-k32-release a scrollable long article so we can verify exact scrollTop restoration on return!
    env = copy.deepcopy(f6['envelope'])
    long_blocks = [
        {'type': 'p', 'text': f'第 {i + 1} 段合成深度评测：本次发布的 K3.2 版本在长上下文代码检索与稀疏注意力缓存上均有稳定提升。' * 4}
        for i in range(28)
    ]
    for it in env['items']:
        if it['id'] == 'kimi-blog:f6-k32-release':
            it['blocks'] = long_blocks
            it['body'] = '\n\n'.join(b['text'] for b in long_blocks)
        elif it['id'] == 'x-karpathy:f6-k32-review':
            it['body'] = '合成推文长评：实测了刚发布的 K3.2，长代码上下文的 KV 显存占用下降非常明显，值得工程团队复测。' * 12

    site = _build_site(tmp_path, env, now, name=f'v_{viewport["width"]}x{viewport["height"]}_{scheme}')
    round_doc = _read_json(site / 'data' / 'round.json')
    expected_order = [it['id'] for it in round_doc['items']]
    assert 'kimi-blog:f6-k32-release' in expected_order

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            ctx = browser.new_context(
                viewport=viewport,
                color_scheme=scheme,
                is_mobile=touch,
                has_touch=touch,
                timezone_id='Asia/Shanghai',
            )
            page = ctx.new_page()
            errors: list[str] = []
            page.on('pageerror', lambda e: errors.append(f'pageerror: {e}'))
            page.on('console', lambda m: errors.append(f'console.error: {m.text}') if m.type == 'error' else None)

            def serve(route):
                url = urlsplit(route.request.url)
                if url.netloc != 'rebang.test':
                    route.abort()
                    return
                rel = url.path.lstrip('/') or 'index.html'
                target = site / rel
                if target.is_file():
                    route.fulfill(path=str(target))
                else:
                    route.fulfill(status=404, body='not found')

            page.route('**/*', serve)
            page.goto('https://rebang.test/', wait_until='networkidle')
            page.locator('#app:not([aria-busy])').wait_for(timeout=10000)

            # 1) Zero new bottom tabbar entry & zero horizontal overflow
            assert page.locator('.tabbar button').count() == 5
            overflow = page.evaluate('document.documentElement.scrollWidth - window.innerWidth')
            assert overflow <= 0, f'horizontal overflow {overflow}px on {viewport} {scheme}'

            # 2) item:1006 方案 A：频道首页零简报/导读堆叠，进入「简报」页切「本轮导读」子视图
            assert page.locator('#sgBriefHost, #sgRoundBlock, #sgFiveMinBlock, #readerGuideList').count() == 0
            if viewport['width'] >= 1024 and viewport['height'] > 520:
                page.locator('.desk-nav [data-desk-view="brief"]').click()
            elif viewport['width'] >= 768 and viewport['height'] > 520:
                page.locator('#miniRail [data-rail-view="brief"]').click()
            elif viewport['height'] <= 520:
                page.locator('#btnExpandNav').click()
                page.locator('.desk-nav [data-desk-view="brief"]').click()
            else:
                page.locator('.tabbar [data-view="brief"]').click()

            page.wait_for_selector('#view-brief.on #briefSubTabs [data-brief-tab="round"]')
            page.locator('#briefSubTabs [data-brief-tab="round"]').click()
            round_sel = '#briefRoundPanel'
            page.wait_for_selector(f'{round_sel} #briefRoundList[data-guide-source="round"] [data-round-id]')

            dom_order_before = page.evaluate(
                f'() => [...document.querySelectorAll({json.dumps(round_sel + " [data-round-id]")})].map(e => e.dataset.roundId)'
            )
            assert dom_order_before == expected_order

            # 3) Open long article A from round guide, scroll down to bottom, expand cross-mentions, jump to B
            page.locator(f'{round_sel} [data-round-id="kimi-blog:f6-k32-release"]').first.click()
            page.wait_for_selector('#articleView.on #artCrossMentions:not([hidden])')
            # Collapsed by default (按需展开) & strictly labeled 「同样提到」 without consensus claims
            assert page.locator('#artCrossMentions [data-cm-toggle]').get_attribute('aria-expanded') == 'false'
            assert page.locator('#artCrossMentions [data-cm-panel]').is_hidden()
            cm_toggle_text = page.locator('#artCrossMentions [data-cm-toggle]').inner_text()
            assert '另一侧同样提到（1）' in cm_toggle_text
            assert '共识' not in cm_toggle_text and '印证' not in cm_toggle_text

            # Expand cross-mentions and scroll item into view, then record exact scrollTop right before clicking B
            page.locator('#artCrossMentions [data-cm-toggle]').scroll_into_view_if_needed()
            page.locator('#artCrossMentions [data-cm-toggle]').click()
            cm_item = page.locator('#artCrossMentions [data-cm-panel]:not([hidden]) [data-cm-item="x-karpathy:f6-k32-review"]')
            cm_item.wait_for(state='visible')
            cm_item.scroll_into_view_if_needed()
            cm_panel_text = page.locator('#artCrossMentions [data-cm-panel]').inner_text()
            assert '同样提到' in cm_panel_text
            assert '共识' not in cm_panel_text and '印证' not in cm_panel_text

            saved_scroll = page.evaluate('Math.round(document.querySelector("#articleBody").scrollTop)')
            assert saved_scroll > 100, f'expected scrollable article A, got scrollTop={saved_scroll}'

            cm_item.click()
            page.wait_for_function("() => location.hash.includes('x-karpathy%3Af6-k32-review')")
            assert 'KV 显存占用下降非常明显' in page.locator('#articleBody').inner_text()
            assert page.evaluate('document.documentElement.scrollWidth - window.innerWidth') <= 0

            # 4) First Back: MUST restore Article A at exact saved scrollTop (with cross-mentions state preserved)!
            page.locator('#btnBack').click()
            page.wait_for_function("() => location.hash.includes('kimi-blog%3Af6-k32-release')")
            page.wait_for_selector('#artCrossMentions [data-cm-panel]:not([hidden])')
            page.wait_for_timeout(120)
            restored_scroll = page.evaluate('Math.round(document.querySelector("#articleBody").scrollTop)')
            assert abs(restored_scroll - saved_scroll) <= 8, (
                f'scrollTop not restored accurately: saved={saved_scroll}, restored={restored_scroll}'
            )

            # 5) Second Back: MUST close article and return to 「本轮导读」 sub-tab with A faded (same order!) & main stream UNPOLLUTED
            page.locator('#btnBack').click()
            page.wait_for_function("() => !document.querySelector('#articleView').classList.contains('on')")
            page.wait_for_selector('#view-brief.on #briefSubTabs [data-brief-tab="round"].active')
            dom_order_after = page.evaluate(
                f'() => [...document.querySelectorAll({json.dumps(round_sel + " [data-round-id]")})].map(e => e.dataset.roundId)'
            )
            assert dom_order_after == expected_order, 'round order must never jump after reading'
            assert page.locator(f'{round_sel} [data-round-id="kimi-blog:f6-k32-release"]').evaluate(
                'el => el.classList.contains("is-round-read")'
            )
            # Main stream sg_read_ids_v1 must NOT have kimi-blog:f6-k32-release marked read!
            main_read_ids = page.evaluate("() => JSON.parse(localStorage.getItem('sg_read_ids_v1') || '[]')")
            assert 'kimi-blog:f6-k32-release' not in main_read_ids

            # 6) Read remaining round items -> verify 「本轮已看完」 + direct channels/blogger actions, still zero main-stream batch marking
            for rid in expected_order:
                if rid == 'kimi-blog:f6-k32-release':
                    continue
                page.locator(f'{round_sel} [data-round-id="{rid}"]').first.click()
                page.wait_for_selector('#articleView.on')
                page.locator('#btnBack').click()
                page.wait_for_function("() => !document.querySelector('#articleView').classList.contains('on')")
                page.wait_for_selector('#view-brief.on #briefSubTabs [data-brief-tab="round"].active')

            done_box = page.locator(f'{round_sel} [data-round-done]')
            done_box.wait_for(state='visible')
            assert '本轮已看完' in done_box.inner_text()
            assert done_box.locator('[data-round-go="channels"]').is_visible()
            assert done_box.locator('[data-round-go="blogger"]').is_visible()
            final_main_read = page.evaluate("() => JSON.parse(localStorage.getItem('sg_read_ids_v1') || '[]')")
            assert final_main_read == main_read_ids, f'completing round must not batch-mark main stream: {final_main_read}'

            # Final overflow & console error check
            assert page.evaluate('document.documentElement.scrollWidth - window.innerWidth') <= 0
            assert errors == [], f'unexpected console/page errors: {errors}'
        finally:
            browser.close()

"""Wave-1C (item:989): YouTube duration merge, Shorts filtering, chapter parsing & Chinese gate passthrough."""
import json
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from rebang.bloggers import youtube as yt
from rebang.bloggers.feed import FeedError
from rebang.chinese_news import orig_text_payload, site_item
from rebang.contract.schema import validate_item

NOW = '2026-12-25T21:00:00+08:00'
CID = 'UCXl4i9dYBrFOabk0xGmbkRA'
PLATFORM = {'id': 'youtube', 'name': 'YouTube'}


def _account(**overrides):
    base = {'handle': CID, 'name': 'Synthetic Channel', 'home': f'https://www.youtube.com/channel/{CID}'}
    base.update(overrides)
    return base


def _rss_bytes(entries):
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom"'
        ' xmlns:yt="http://www.youtube.com/xml/schemas/2015"'
        ' xmlns:media="http://search.yahoo.com/mrss/">',
    ]
    for e in entries:
        vid = e['video_id']
        href = e.get('href', f'https://www.youtube.com/watch?v={vid}')
        parts.append(
            f'<entry>'
            f'<yt:videoId>{escape(vid)}</yt:videoId>'
            f'<title>{escape(e["title"])}</title>'
            f'<link rel="alternate" href="{escape(href)}"/>'
            f'<published>{escape(e["published"])}</published>'
            f'<media:group>'
            f'<media:description>{escape(e.get("description", ""))}</media:description>'
            f'<media:thumbnail url="https://i.ytimg.com/vi/{escape(vid)}/hqdefault.jpg"/>'
            f'</media:group>'
            f'</entry>'
        )
    parts.append('</feed>')
    return ''.join(parts).encode('utf-8')


def _videos_html(rows, *, use_video_renderer=False):
    if use_video_renderer:
        items = [
            {
                'videoRenderer': {
                    'videoId': r['video_id'],
                    'title': {'runs': [{'text': r.get('title', 'Video')}]},
                    'lengthText': {'simpleText': r['duration']},
                }
            }
            for r in rows
        ]
    else:
        items = [
            {
                'lockupViewModel': {
                    'contentType': 'LOCKUP_CONTENT_TYPE_VIDEO',
                    'contentId': r['video_id'],
                    'metadata': {'lockupMetadataViewModel': {'title': {'content': r.get('title', 'Video')}}},
                    'contentImage': {
                        'thumbnailViewModel': {
                            'overlays': [
                                {'thumbnailBottomOverlayViewModel': {'badges': [{'thumbnailBadgeViewModel': {'text': r['duration']}}]}}
                            ]
                        }
                    },
                }
            }
            for r in rows
        ]
    payload = json.dumps({'items': items}, ensure_ascii=False)
    return f'<html><body><script>var ytInitialData = {payload};</script></body></html>'.encode('utf-8')


# ---------- 1. RSS + /videos duration merge & graceful degradation ----------


@pytest.mark.parametrize('use_video_renderer', [False, True])
def test_rss_merges_duration_from_channel_videos_and_caches(use_video_renderer):
    rss = _rss_bytes([
        {
            'video_id': 'VID00000001',
            'title': 'Deep Robotics Talk',
            'published': '2026-12-24T10:00:00Z',
            'description': '00:00:00 – Intro\n00:10:00 – Core\n01:30:00 – Beyond duration',
        },
        {
            'video_id': 'VID00000002',
            'title': 'Short Talk',
            'published': '2026-12-23T10:00:00Z',
            'description': 'No timestamps in this description.',
        },
    ])
    videos_page = _videos_html(
        [
            {'video_id': 'VID00000001', 'duration': '1:10:46'},
            {'video_id': 'VID00000002', 'duration': '15:14'},
        ],
        use_video_renderer=use_video_renderer,
    )
    calls = []

    def http(url):
        calls.append(url)
        if 'feeds/videos.xml' in url:
            return rss
        if url.endswith('/videos'):
            return videos_page
        raise AssertionError(f'unexpected url {url}')

    cache = {}
    items, via = yt.channel_posts(http, PLATFORM, _account(), NOW, cache=cache, sleep=lambda _: None)
    assert via == 'rss'
    assert calls == [yt.FEED.format(CID), yt.VIDEOS.format(CID)]
    assert len(items) == 2 and all(validate_item(i) == [] for i in items)

    m0 = items[0]['blogger']['media'][0]
    m1 = items[1]['blogger']['media'][0]
    assert m0['duration_ms'] == 4246000
    assert m0['chapters'] == [
        {'start_s': 0, 'title': 'Intro'},
        {'start_s': 600, 'title': 'Core'},
    ]
    assert m1['duration_ms'] == 914000
    assert 'chapters' not in m1
    assert cache['VID00000001']['duration_ms'] == 4246000
    assert cache['VID00000001']['published'] == '2026-12-24T10:00:00Z'

    # Subsequent run: /videos fails -> falls back silently to RSS + cached duration_ms.
    def http_videos_down(url):
        if 'feeds/videos.xml' in url:
            return rss
        raise FeedError('timeout')

    items2, via2 = yt.channel_posts(http_videos_down, PLATFORM, _account(), NOW, cache=cache, sleep=lambda _: None)
    assert via2 == 'rss' and len(items2) == 2
    assert items2[0]['blogger']['media'][0]['duration_ms'] == 4246000
    assert items2[1]['blogger']['media'][0]['duration_ms'] == 914000


@pytest.mark.parametrize('videos_failure', [FeedError('http_status'), FeedError('timeout'), OSError('reset'), b'<html>no data</html>'])
def test_channel_videos_failure_degrades_silently_to_rss(videos_failure):
    rss = _rss_bytes([
        {
            'video_id': 'VID00000009',
            'title': 'Fallback Safe Video',
            'published': '2026-12-24T08:00:00Z',
            'description': '00:00 Intro\n02:30 Details',
        }
    ])

    def http(url):
        if 'feeds/videos.xml' in url:
            return rss
        if isinstance(videos_failure, Exception):
            raise videos_failure
        return videos_failure

    items, via = yt.channel_posts(http, PLATFORM, _account(), NOW, sleep=lambda _: None)
    assert via == 'rss' and len(items) == 1
    assert validate_item(items[0]) == []
    media = items[0]['blogger']['media'][0]
    assert 'duration_ms' not in media
    assert media['chapters'] == [
        {'start_s': 0, 'title': 'Intro'},
        {'start_s': 150, 'title': 'Details'},
    ]


# ---------- 2. Shorts filtering & all-Shorts safe fallback ----------


def test_shorts_filtered_before_max_items_per_run_protects_regular_videos():
    # Dwarkesh-style: 8 newer Shorts + 2 older regular videos with max_items_per_run=2.
    entries = [
        {
            'video_id': f'SHR0000000{i}',
            'title': f'Short Clip {i}',
            'href': f'https://www.youtube.com/shorts/SHR0000000{i}',
            'published': f'2026-12-{24 - i // 2:02d}T{18 - (i % 2):02d}:00:00Z',
            'description': 'Short clip',
        }
        for i in range(8)
    ]
    entries.extend([
        {
            'video_id': 'REG00000001',
            'title': 'Full Interview Episode 1',
            'href': 'https://www.youtube.com/watch?v=REG00000001',
            'published': '2026-12-18T12:00:00Z',
            'description': '00:00:00 – Opening\n00:25:00 – Scaling',
        },
        {
            'video_id': 'REG00000002',
            'title': 'Full Interview Episode 2',
            'href': 'https://www.youtube.com/watch?v=REG00000002',
            'published': '2026-12-17T12:00:00Z',
            'description': 'Long discussion',
        },
    ])
    rss = _rss_bytes(entries)
    videos_page = _videos_html([
        {'video_id': 'REG00000001', 'duration': '1:35:00'},
        {'video_id': 'REG00000002', 'duration': '52:10'},
    ])

    def http(url):
        return rss if 'feeds/videos.xml' in url else videos_page

    items, via = yt.channel_posts(http, PLATFORM, _account(max_items_per_run=2), NOW, limit=10, sleep=lambda _: None)
    assert via == 'rss'
    assert [i['id'].split(':')[-1] for i in items] == ['REG00000001', 'REG00000002']
    assert items[0]['blogger']['media'][0]['duration_ms'] == 5700000
    assert items[1]['blogger']['media'][0]['duration_ms'] == 3130000


def test_all_shorts_rss_is_safely_retained_to_avoid_false_dead_source():
    rss = _rss_bytes([
        {
            'video_id': 'SHRT0000001',
            'title': 'Only Short 1',
            'href': 'https://www.youtube.com/shorts/SHRT0000001',
            'published': '2026-12-24T12:00:00Z',
        },
        {
            'video_id': 'SHRT0000002',
            'title': 'Only Short 2',
            'href': 'https://www.youtube.com/shorts/SHRT0000002',
            'published': '2026-12-23T12:00:00Z',
        },
    ])

    def http(url):
        if 'feeds/videos.xml' in url:
            return rss
        raise FeedError('http_status')

    items, via = yt.channel_posts(http, PLATFORM, _account(max_items_per_run=2), NOW, sleep=lambda _: None)
    assert via == 'rss'
    assert [i['id'].split(':')[-1] for i in items] == ['SHRT0000001', 'SHRT0000002']
    assert all(validate_item(i) == [] for i in items)


# ---------- 3. Chapter parsing: 5 formats, Karpathy errata, bounds, cap, omission ----------


@pytest.mark.parametrize(
    'desc,expected',
    [
        # Format 1: 00:00:00 – 标题
        (
            '00:00:00 – Will LLMs learn robotics?\n00:10:22 – Learning from experience',
            [{'start_s': 0, 'title': 'Will LLMs learn robotics?'}, {'start_s': 622, 'title': 'Learning from experience'}],
        ),
        # Format 2: (00:00:00) – 标题
        (
            '(00:00:00) – Too dangerous for the public\n(00:04:02) – Internal vs external gap',
            [{'start_s': 0, 'title': 'Too dangerous for the public'}, {'start_s': 242, 'title': 'Internal vs external gap'}],
        ),
        # Format 3: 0:00:00 – 标题
        (
            '0:00:00 – Superintelligence by 2029?\n1:04:31 – Why it is too early to pause',
            [{'start_s': 0, 'title': 'Superintelligence by 2029?'}, {'start_s': 3871, 'title': 'Why it is too early to pause'}],
        ),
        # Format 4: 00:01:37 标题 (non-zero start + bilingual)
        (
            '00:01:37 Embodiment as a Prerequisite for AI4S——具身是AI4S的前置\n'
            '00:23:04 “Science Is Counterintuitive”——“科学是反直觉的”',
            [
                {'start_s': 97, 'title': 'Embodiment as a Prerequisite for AI4S——具身是AI4S的前置'},
                {'start_s': 1384, 'title': '“Science Is Counterintuitive”——“科学是反直觉的”'},
            ],
        ),
        # Format 5: 00:00 标题 / 0:00 标题 + trailing URL stripped
        (
            '00:00 Introduction https://example.test/intro\n01:12 Is It Irrational?\n08:02 Why Haven\'t We Found Them?',
            [
                {'start_s': 0, 'title': 'Introduction'},
                {'start_s': 72, 'title': 'Is It Irrational?'},
                {'start_s': 482, 'title': "Why Haven't We Found Them?"},
            ],
        ),
    ],
)
def test_parse_chapters_supports_all_five_observed_formats(desc, expected):
    assert yt.parse_chapters(desc) == expected


def test_parse_chapters_truncates_karpathy_trailing_errata_and_skips_stray_prefix():
    karpathy_desc = '\n'.join([
        'Building GPT from scratch.',
        '00:00:00 intro: ChatGPT, Transformers, nanoGPT',
        '00:07:52 reading and exploring the data',
        '00:45:10 self-attention math',
        '01:54:32 outro and next steps',
        '',
        'Errata / corrections:',
        '00:57:00 Oops I misspoke about scale factor',
        '01:20:05 Oops another correction',
        '01:25:00 Third correction',
        '01:30:00 Fourth correction',
        '01:35:00 Fifth correction',
    ])
    got = yt.parse_chapters(karpathy_desc, duration_ms=6980000)
    assert [c['start_s'] for c in got] == [0, 472, 2710, 6872]
    assert all('Oops' not in c['title'] for c in got)

    # Leading stray single timestamp before actual chapters is skipped.
    stray_prefix = '\n'.join([
        '09:30 Best moment preview',
        '00:00 开场',
        '03:15 正片开始',
        '08:00 总结',
    ])
    assert [c['start_s'] for c in yt.parse_chapters(stray_prefix)] == [0, 195, 480]

    # Duplicate timestamp triggers backtrack truncation (strictly monotonic).
    dup = '00:00 第一章\n02:00 第二章\n02:00 重复时间戳\n05:00 第三章'
    assert [c['start_s'] for c in yt.parse_chapters(dup)] == [0, 120]


def test_parse_chapters_caps_count_clips_titles_filters_bounds_and_omits_invalid():
    # Cap at MAX_CHAPTERS (40) and clip overlong title.
    many_lines = [f'{i // 60:02d}:{i % 60:02d}:00 章节 {i} ' + ('长标题' * 50) for i in range(55)]
    got = yt.parse_chapters('\n'.join(many_lines))
    assert len(got) == yt.MAX_CHAPTERS == 40
    assert all(len(c['title']) <= yt.CHAPTER_TITLE_MAX_CHARS + 1 for c in got)
    assert got[0]['title'].endswith('…')

    # Out-of-bounds timestamps (>= duration_ms / 1000) filtered out.
    bounded = '00:00 开场\n05:00 核心\n10:00 恰好越界\n12:00 明显越界'
    assert yt.parse_chapters(bounded, duration_ms=600_000) == [
        {'start_s': 0, 'title': '开场'},
        {'start_s': 300, 'title': '核心'},
    ]

    # Invalid / single / all-out-of-bounds / mismatched brackets -> empty list.
    assert yt.parse_chapters('No timestamps here at all.') == []
    assert yt.parse_chapters('00:00 Only one timestamp') == []
    assert yt.parse_chapters('12:00 Beyond\n15:00 Way beyond', duration_ms=600_000) == []
    assert yt.parse_chapters('(00:00 Mismatched\n01:00) Also mismatched') == []
    assert yt.parse_chapters('00:75 Invalid seconds\n01:65 Invalid minutes') == []


def test_youtube_module_has_zero_regex_lookbehind():
    src = Path(yt.__file__).read_text(encoding='utf-8')
    assert '(?<=' not in src and '(?<!' not in src


# ---------- 4. chinese_news.py safe passthrough & Chinese gate zero-regression ----------


def _youtube_item(*, lang='en', title, summary, body, chapters=None, duration_ms=3600000, translated=False, translation=None):
    media = {
        'type': 'youtube',
        'url': 'https://www.youtube-nocookie.com/embed/VID00000001',
        'preview_url': 'https://i.ytimg.com/vi/VID00000001/hqdefault.jpg',
        'duration_ms': duration_ms,
    }
    if chapters is not None:
        media['chapters'] = chapters
    item = {
        'id': f'youtube-{CID}:VID00000001',
        'kind': 'post',
        'channel': None,
        'source_id': f'youtube-{CID}',
        'source_name': 'Synthetic Channel',
        'title': title,
        'summary': summary,
        'body': body,
        'url': 'https://www.youtube.com/watch?v=VID00000001',
        'image': {'url': media['preview_url'], 'width': 480, 'height': 360},
        'published_at': NOW,
        'fetched_at': NOW,
        'lang': lang,
        'blogger': {
            'platform': 'youtube',
            'handle': CID,
            'display_name': 'Synthetic Channel',
            'media': [media],
            'quote': None,
        },
        'translated': translated,
    }
    if translation is not None:
        item['translation'] = translation
    return item


def test_chinese_news_passthrough_pure_chinese_and_bilingual_chapters_without_leaking_english_body():
    # 1) Pure Chinese video with Chinese chapters.
    zh_item = _youtube_item(
        lang='zh',
        title='157. 复盘 AI 产品史与 Agent 入口',
        summary='与嘉宾讨论 AI 产品史和重构服务业。',
        body='00:01:24 AI产品史\n00:20:49 PA集中出现的根源\n00:41:57 重构服务业',
        chapters=[
            {'start_s': 84, 'title': 'AI产品史'},
            {'start_s': 1249, 'title': 'PA集中出现的根源'},
            {'start_s': 2517, 'title': '重构服务业'},
        ],
    )
    pub_zh = site_item(zh_item)
    assert pub_zh is not None
    assert pub_zh['blogger']['media'][0]['chapters'] == [
        {'start_s': 84, 'title': 'AI产品史'},
        {'start_s': 1249, 'title': 'PA集中出现的根源'},
        {'start_s': 2517, 'title': '重构服务业'},
    ]

    # 2) Translated English YouTube video with bilingual chapters (张小珺 style):
    #    chapters pass through cleanly, raw English body MUST remain stripped to '', orig_text_payload stays None.
    bilingual_chapters = [
        {'start_s': 97, 'title': 'Embodiment as a Prerequisite for AI4S——具身是AI4S的前置'},
        {'start_s': 1384, 'title': 'An Obsession with the “Fishing Rod”——对“鱼竿”的执念'},
        {'start_s': 2371, 'title': 'Cleanliness, Racing, and the Need for Order——洁癖、赛车和强迫症'},
        {'start_s': 3000, 'title': 'Chapter 1: Darkness 黑暗'},
    ]
    en_bilingual = _youtube_item(
        lang='en',
        title='Stanford Interview on AI4S and Robotics',
        summary='A deep English conversation with a researcher.',
        body='Secret untranslated English body prose that must never appear publicly.',
        chapters=bilingual_chapters,
        translated=True,
        translation={
            'title': '斯坦福访谈：AI4S 与机器人前沿',
            'summary': '与研究者深入探讨科学智能与具身前沿。',
            'engine': 'test-mt',
            'label': '机器翻译',
        },
    )
    pub_bi = site_item(en_bilingual)
    assert pub_bi is not None
    assert pub_bi['body'] == ''
    assert pub_bi['blocks'] == []
    assert pub_bi['translation']['body'] == ''
    assert 'Secret untranslated English body' not in json.dumps(pub_bi, ensure_ascii=False)
    assert pub_bi['blogger']['media'][0]['chapters'] == bilingual_chapters
    assert orig_text_payload(en_bilingual, pub_bi) is None


def test_chinese_news_strips_untranslated_english_chapters_and_preserves_gate():
    # 1) Untranslated English YouTube post MUST stay blocked even when Chinese chapters are attached.
    untranslated = _youtube_item(
        lang='en',
        title='Untranslated English Video Title',
        summary='Untranslated English summary paragraph.',
        body='Untranslated English description body.',
        chapters=[
            {'start_s': 0, 'title': '开场介绍'},
            {'start_s': 120, 'title': '核心讨论'},
        ],
    )
    assert site_item(untranslated) is None

    # 2) Translated English YouTube post with pure English long chapter titles -> English chapters stripped,
    #    'chapters' field omitted (not empty []), raw English body stripped.
    en_chapters_only = _youtube_item(
        lang='en',
        title='Are big labs about to eat robotics?',
        summary='English podcast episode summary.',
        body='Secret English description body with long prose.',
        chapters=[
            {'start_s': 0, 'title': 'Will LLMs just learn to use robots on their own?'},
            {'start_s': 622, 'title': 'Robotics has less data, so learning from experience will matter more'},
            {'start_s': 1029, 'title': 'This is a long untranslated English sentence with 一 word'},
            {'start_s': 1500, 'title': 'First English sentence. Second English sentence. —— 伪双语'},
            {'start_s': 1800, 'title': 'Line one English\nLine two —— 注入换行'},
        ],
        translated=True,
        translation={
            'title': '大实验室会吞并机器人领域吗？',
            'summary': '关于大模型与机器人数据瓶颈的深度对话。',
            'engine': 'test-mt',
            'label': '机器翻译',
        },
    )
    pub_en = site_item(en_chapters_only)
    assert pub_en is not None
    assert pub_en['body'] == ''
    assert 'chapters' not in pub_en['blogger']['media'][0]
    serialized = json.dumps(pub_en, ensure_ascii=False)
    assert 'Secret English description' not in serialized
    assert 'Will LLMs just learn' not in serialized
    assert '伪双语' not in serialized
    assert '注入换行' not in serialized

    # 3) Mixed valid/invalid/translated chapters: keeps valid Chinese, title_zh, drops bool/out-of-bounds/extra keys.
    mixed = _youtube_item(
        lang='en',
        title='Mixed Chapters Video',
        summary='English summary.',
        body='Secret English body.',
        duration_ms=1000_000,
        chapters=[
            {'start_s': True, 'title': '布尔时间戳应被拒'},
            {'start_s': 0, 'title': 'English intro', 'title_zh': '开场导览', 'extra_field': 'drop_me'},
            {'start_s': 200, 'title': 'Will LLMs replace engineers completely?'},
            {'start_s': 100, 'title': '倒退时间戳应被拒'},
            {'start_s': 400, 'title': '核心架构拆解'},
            {'start_s': 1200, 'title': '越界章节应被拒'},
        ],
        translated=True,
        translation={
            'title': '混合章节测试视频',
            'summary': '中文测试摘要。',
            'engine': 'test-mt',
            'label': '机器翻译',
        },
    )
    pub_mixed = site_item(mixed)
    assert pub_mixed is not None
    assert pub_mixed['body'] == ''
    assert pub_mixed['blogger']['media'][0]['chapters'] == [
        {'start_s': 0, 'title': '开场导览'},
        {'start_s': 400, 'title': '核心架构拆解'},
    ]

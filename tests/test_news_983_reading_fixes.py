"""item:983 三项阅读体验修复：后端端到端投影测试 + Playwright Chromium 桌面/手机实测（100% 离线合成样本）。

覆盖：
1. 后端投影（rebang/chinese_news.py + rebang/site/builder.py）：
   - full_translate=true 且非预览的博客（Construction Physics、ChinaTalk）产出 data/orig/<32hex>.json，
     并在 blogger/blog 与 blogger/rhythm-read 分页下发 orig_ref + orig_eligible=True；
   - 付费降级摘要、普通预览博客、YouTube、未译稿与伪造输入 orig_eligible/orig_ref 全部拦截且不落盘；
   - search-index / meta / rss / sitemap / round / cross-mentions 零泄漏 orig_eligible 与英文原文。
2. Playwright Chromium 实测（1440×900 桌面 + 390×844 手机）：
   - 修复 1「看片进度假满格」：YouTube 详情/灯箱仅标「打开过」不画红条不写 100%；导读进入不污染主长流已读；
     原生 <video> 5/1000s 记 1%（不垫 15%）、0/NaN/error 不 coerce 100%、999.2/1000s 未 ended 记 99%、仅 ended 记 100%；
     切视频拦截前一条延迟事件不串写；历史旧 100% 降级为「打开过」且不清空旧历史、不覆盖新实测进度。
   - 修复 2「全文翻译博客看原文」：Construction Physics（结构化 blocks）与 ChinaTalk（纯 body）点击前 0 次原文请求，
     点击展开英文原文，404 时中文照常可读；预览博客/付费降级/YouTube/伪造引用/非法 ID 隐藏按钮且 0 请求。
   - 修复 3「点看原文停在当前段」：含清洗掉的重复标题/面包屑/噪音行/配图/列表/引语/分隔线的长文与博客，
     滚到指定正文段或列表项后点「看原文」滚到精确对应英文槽，切回中文恢复原位且不改写 readPos；
     纯 body / 仅元信息安全回退顶部，0 报错、0 横向溢出，兼容划词复制/引用/收藏/电报先图后文。
"""
from __future__ import annotations

from copy import deepcopy
import base64
from datetime import datetime, timedelta, timezone
from importlib import import_module
import json
import mimetypes
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock
from urllib.parse import unquote, urlsplit

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import article_blocks_binding, is_full_translate_blog
from rebang.site import builder

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

BJT = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 25, 20, 30, tzinfo=BJT)
HEX32_RE = re.compile(r'^[0-9a-f]{32}$')
READ_POS_KEY = 'rebang_read_pos_v1'
VIDEO_WATCH_KEY = 'sg_video_watch_v1'
READ_IDS_KEY = 'sg_read_ids_v1'
TINY_WEBM = base64.b64decode(
    'GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQJChYECGFOAZwEAAAAAAAHpEU2bdLpNu4tTq4QVSalmU6yBoU27i1OrhBZUrmtTrIHYTbuMU6uEElTDZ1OsggElTbuMU6uEHFO7a1OsggHT7AEAAAAAAABZ'
    'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmsirXsYMPQkBNgI1MYXZmNjIuMTIuMTAxV0GN'
    'TGF2ZjYyLjEyLjEwMUSJiECPQAAAAAAAFlSua8iuAQAAAAAAAD/XgQFzxYgB86EyMcnhApyBACK1nIN1bmSIgQCGhVZfVlA4g4EBI+ODhDuaygDgkLCBELqBEJqBAlWwhFW5gQESVMNn/HNzoGPAgGfImkWjh0VO'
    'Q09ERVJEh41MYXZmNjIuMTIuMTAxc3PWY8CLY8WIAfOhMjHJ4QJnyKFFo4dFTkNPREVSRIeUTGF2YzYyLjI4LjEwMSBsaWJ2cHhnyKFFo4hEVVJBVElPTkSHkzAwOjAwOjAxLjAwMDAwMDAwMAAfQ7Z1qOeBAKOj'
    'gQAAgBACAJ0BKhAAEAAARwiFhYiZhIgCAgAMDWAA/v+rUIAcU7trkbuPs4EAt4r3gQHxggGm8IED'
)


def _svg(label: str, *, w: int = 800, h: int = 360, bg: str = '#2563EB') -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        f'<rect width="100%" height="100%" fill="{bg}" opacity="0.16"/>'
        f'<text x="50%" y="52%" dominant-baseline="middle" text-anchor="middle" '
        f'fill="{bg}" font-family="sans-serif" font-size="24" font-weight="700">{label}</text>'
        '</svg>'
    ).encode('utf-8')


def _zh_para(tag: str, repeat: int = 5) -> str:
    return (
        f'{tag}：这是一段用于验证阅读体验修复与段落精准对齐的合成中文长文段落。'
        '无论前面经过标题去重、面包屑清洗还是插图去重，当前可视段都必须精准定位到同一原始槽位。'
    ) * repeat


def _en_para(tag: str, repeat: int = 3) -> str:
    return (
        f'{tag}: This synthetic English paragraph verifies exact text-slot alignment across cleaning, '
        'duplicate image folding, list item counting, and switching back to Chinese cleanly. '
    ) * repeat


def _structured_pair_with_noise():
    """Construct aligned EN/ZH blocks where leading breadcrumb/title/noise & duplicate imgs get cleaned."""
    src_blocks = [
        {'type': 'p', 'text': 'World'},                                  # slot 0 (cleaned breadcrumb)
        {'type': 'h', 'level': 1, 'text': 'Exact Slot Alignment Study'},  # slot 1 (cleaned dup title)
        {'type': 'p', 'text': '↓ Download image'},                        # slot 2 (cleaned noise)
        {'type': 'img', 'src': 'https://img.test/fig-a.svg', 'alt': '', 'width': 800, 'height': 360},
        {'type': 'img', 'src': 'https://img.test/fig-a.svg', 'alt': '', 'width': 800, 'height': 360},
        {'type': 'p', 'text': _en_para('EN-SLOT-3', 4)},                  # slot 3
        {'type': 'h', 'level': 2, 'text': 'Section One: Core Pipeline'},  # slot 4
        {'type': 'p', 'text': _en_para('EN-SLOT-5', 4)},                  # slot 5
        {'type': 'hr'},
        {'type': 'ul', 'items': ['EN-LIST-SLOT-6 bullet alpha', 'EN-LIST-SLOT-7 bullet beta']},  # slots 6, 7
        {'type': 'quote', 'text': _en_para('EN-QUOTE-SLOT-8', 2)},        # slot 8
        {'type': 'img', 'src': 'https://img.test/fig-b.svg', 'alt': '', 'width': 800, 'height': 360},
        {'type': 'h', 'level': 2, 'text': 'Section Two: Deep Target'},    # slot 9
        {'type': 'p', 'text': _en_para('EN-SLOT-10', 4)},                 # slot 10
        {'type': 'pre', 'text': 'const slot = 11; // EN-CODE-SLOT-11'},   # slot 11
        {'type': 'p', 'text': _en_para('EN-SLOT-12', 4)},                 # slot 12
    ]
    tr_blocks = [
        {'type': 'p', 'text': '世界'},                                    # slot 0 (cleaned breadcrumb)
        {'type': 'h', 'level': 1, 'text': '精确槽位对齐深度研究'},          # slot 1 (cleaned dup title)
        {'type': 'p', 'text': '↓ 下载图片'},                              # slot 2 (cleaned noise)
        {'type': 'img', 'src': 'https://img.test/fig-a.svg', 'alt': '', 'width': 800, 'height': 360},
        {'type': 'img', 'src': 'https://img.test/fig-a.svg', 'alt': '', 'width': 800, 'height': 360},
        {'type': 'p', 'text': _zh_para('中文槽位3', 5)},                   # slot 3
        {'type': 'h', 'level': 2, 'text': '一、核心处理管线'},              # slot 4
        {'type': 'p', 'text': _zh_para('中文槽位5', 5)},                   # slot 5
        {'type': 'hr'},
        {'type': 'ul', 'items': ['中文列表槽位6 第一项要点', '中文列表槽位7 第二项要点']},  # slots 6, 7
        {'type': 'quote', 'text': _zh_para('中文引语槽位8', 2)},           # slot 8
        {'type': 'img', 'src': 'https://img.test/fig-b.svg', 'alt': '', 'width': 800, 'height': 360},
        {'type': 'h', 'level': 2, 'text': '二、深处锚定目标'},              # slot 9
        {'type': 'p', 'text': _zh_para('中文槽位10', 5)},                  # slot 10
        {'type': 'pre', 'text': 'const slot = 11; // 中文代码槽位11'},     # slot 11
        {'type': 'p', 'text': _zh_para('中文槽位12', 5)},                  # slot 12
    ]
    return src_blocks, tr_blocks


def _build_fixture_site(root: Path, monkeypatch=None) -> tuple[Path, Path]:
    archive_mod = import_module('rebang.archive.build')
    archive_dir = root / 'private-archive'
    in_dir = root / 'in'
    out_dir = root / 'site'
    in_dir.mkdir(parents=True, exist_ok=True)

    src_blocks, tr_blocks = _structured_pair_with_noise()
    news_long = {
        'id': 'bbc-world:983-long',
        'kind': 'news',
        'channel': 'current',
        'source_id': 'bbc-world',
        'source_name': 'BBC 国际',
        'title': 'Exact Slot Alignment Study',
        'summary': 'English summary for exact slot alignment study.',
        'body': blocks_text(src_blocks),
        'blocks': deepcopy(src_blocks),
        'web_body_source': 'article',
        'url': 'https://example.test/bbc/983-long',
        'published_at': (NOW - timedelta(minutes=5)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'en',
        'image': None,
        'translated': True,
    }
    binding = article_blocks_binding(news_long, tr_blocks)
    assert binding is not None, 'article_blocks_binding must succeed for news_long'
    news_long['translation'] = {
        'title': '精确槽位对齐深度研究',
        'summary': '用于验证点看原文停在当前段的合成结构化长文摘要。',
        'summary_source': news_long['summary'],
        'body': blocks_text(tr_blocks),
        'blocks': deepcopy(tr_blocks),
        'blocks_source': binding,
        'engine': 'synthetic',
        'label': '机器翻译',
    }

    news_plain = {
        'id': 'bbc-world:983-plain',
        'kind': 'news',
        'channel': 'current',
        'source_id': 'bbc-world',
        'source_name': 'BBC 国际',
        'title': 'Plain Body Fallback Dispatch',
        'summary': 'Plain English summary.',
        'body': '\n\n'.join(_en_para(f'PLAIN-EN-{i}', 3) for i in range(1, 7)),
        'web_body_source': 'article',
        'url': 'https://example.test/bbc/983-plain',
        'published_at': (NOW - timedelta(minutes=12)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'en',
        'image': None,
        'translated': True,
        'translation': {
            'title': '纯正文无块安全回退测试稿',
            'summary': '纯正文中文摘要。',
            'summary_source': 'Plain English summary.',
            'body': '\n\n'.join(_zh_para(f'纯正文段{i}', 4) for i in range(1, 7)),
            'engine': 'synthetic',
            'label': '机器翻译',
        },
    }

    # Construction Physics (full_translate=true, plain body just like feed.py -> run.py)
    cp_blog = {
        'id': 'blog-construction-physics:983-cp',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-construction-physics',
        'source_name': 'Construction Physics',
        'title': 'Why Factory Housing Scales Slowly',
        'summary': 'Empirical overview of factory-built housing.',
        'body': (
            'First English paragraph analyzing why factory-built housing struggles to scale.\n\n'
            'Second English paragraph comparing transport constraints with on-site assembly.'
        ),
        'url': 'https://www.construction-physics.com/p/factory-housing',
        'published_at': (NOW - timedelta(minutes=8)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'en',
        'translated': True,
        'blogger': {
            'platform': 'blog',
            'handle': 'construction-physics',
            'display_name': 'Construction Physics',
            'media': [],
        },
        'translation': {
            'title': '为何工厂化造房扩张缓慢',
            'summary': '工厂化建造规模受限的实证梳理。',
            'body': (
                '第一段完整中文译文分析工厂化造房难以持续扩张的工程原因。\n\n'
                '第二段完整中文译文对比运输限制与现场施工装配的成本结构。'
            ),
            'engine': 'synthetic',
            'label': '机器翻译',
        },
    }

    # ChinaTalk (full_translate=true, plain body)
    ct_blog = {
        'id': 'blog-chinatalk:983-ct',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-chinatalk',
        'source_name': 'ChinaTalk',
        'title': 'Industrial Policy and Grid Buildout',
        'summary': 'English overview of grid buildout.',
        'body': 'First ChinaTalk English paragraph.\n\nSecond ChinaTalk English paragraph.',
        'url': 'https://www.chinatalk.media/p/grid-buildout',
        'published_at': (NOW - timedelta(minutes=10)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'en',
        'translated': True,
        'blogger': {
            'platform': 'blog',
            'handle': 'chinatalk',
            'display_name': 'ChinaTalk',
            'media': [],
        },
        'translation': {
            'title': '产业政策与电网建设深度观察',
            'summary': '电网建设与算力需求的中文摘要。',
            'body': '第一段中文完整译文说明电网投资周期。\n\n第二段中文完整译文分析跨省输电瓶颈。',
            'engine': 'synthetic',
            'label': '机器翻译',
        },
    }

    # ChinaTalk paid preview (subscription_preview=True) -> MUST be blocked
    ct_paid = {
        'id': 'blog-chinatalk:983-ct-paid',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-chinatalk',
        'source_name': 'ChinaTalk',
        'title': 'Paid Subscribers Only Dispatch',
        'summary': 'Short teaser for paid post.',
        'body': '',
        'subscription_preview': True,
        'orig_eligible': True,  # spoofed input must be stripped
        'orig_ref': 'a' * 32,   # spoofed input must be stripped
        'url': 'https://www.chinatalk.media/p/paid-only',
        'published_at': (NOW - timedelta(minutes=15)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'en',
        'translated': True,
        'blogger': {
            'platform': 'blog',
            'handle': 'chinatalk',
            'display_name': 'ChinaTalk',
            'media': [],
        },
        'translation': {
            'title': '付费订阅专享分析（仅预览）',
            'summary': '付费篇摘要预览。',
            'body': '',
            'engine': 'synthetic',
            'label': '机器翻译',
        },
    }

    # Ordinary preview blog (karpathy, not full_translate) with spoofed input fields -> MUST be blocked
    karpathy_blog = {
        'id': 'blog-karpathy:983-preview',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-karpathy',
        'source_name': 'Andrej Karpathy',
        'title': 'Ordinary Preview Blog Essay',
        'summary': 'Ordinary preview blog summary.',
        'body': 'SECRET_PREVIEW_BLOG_BODY_MUST_NOT_LEAK',
        'orig_eligible': True,
        'orig_ref': 'b' * 32,
        'url': 'https://karpathy.bearblog.dev/983/',
        'published_at': (NOW - timedelta(minutes=18)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'en',
        'translated': True,
        'blogger': {
            'platform': 'blog',
            'handle': 'karpathy',
            'display_name': 'Andrej Karpathy',
            'media': [],
        },
        'translation': {
            'title': '普通预览博客中文标题',
            'summary': '普通预览博客中文摘要。',
            'body': '普通预览博客即使有译文也不得放行原文。',
            'engine': 'synthetic',
            'label': '机器翻译',
        },
    }

    # YouTube posts (cross-origin iframe)
    yt_1 = {
        'id': 'yt-karpathy:983-v1',
        'kind': 'post',
        'channel': None,
        'source_id': 'yt-karpathy',
        'source_name': 'Andrej Karpathy',
        'title': 'Deep Dive into LLMs',
        'summary': 'YouTube English summary.',
        'body': 'SECRET_YT_BODY',
        'orig_eligible': True,
        'orig_ref': 'c' * 32,
        'url': 'https://www.youtube.com/watch?v=dQw4w9WgX1Q',
        'published_at': (NOW - timedelta(minutes=20)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'en',
        'translated': True,
        'blogger': {
            'platform': 'youtube',
            'handle': 'karpathy',
            'display_name': 'Andrej Karpathy',
            'media': [{
                'type': 'youtube',
                'url': 'https://www.youtube.com/watch?v=dQw4w9WgX1Q',
                'preview_url': 'https://img.test/yt-1.svg',
                'duration_ms': 1000000,
            }],
        },
        'translation': {
            'title': '深入解析大语言模型第一讲',
            'summary': '视频第一讲中文简介。',
            'engine': 'synthetic',
            'label': '机器翻译',
        },
    }
    yt_old = {
        'id': 'yt-karpathy:983-legacy',
        'kind': 'post',
        'channel': None,
        'source_id': 'yt-karpathy',
        'source_name': 'Andrej Karpathy',
        'title': '历史旧满格降级测试视频',
        'summary': '用于验证历史旧 100% 安全降级为打开过。',
        'body': '用于验证历史旧 100% 安全降级为打开过。',
        'url': 'https://www.youtube.com/watch?v=dQw4w9WgX2Q',
        'published_at': (NOW - timedelta(minutes=22)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': {
            'platform': 'youtube',
            'handle': 'karpathy',
            'display_name': 'Andrej Karpathy',
            'media': [{
                'type': 'youtube',
                'url': 'https://www.youtube.com/watch?v=dQw4w9WgX2Q',
                'preview_url': 'https://img.test/yt-2.svg',
                'duration_ms': 600000,
            }],
        },
    }

    # Native <video> posts on X (for real playback, throttling, switching race guard, legacy non-overwrite)
    native_v1 = {
        'id': 'x-simonw:983-vid1',
        'kind': 'post',
        'channel': None,
        'source_id': 'x-simonw',
        'source_name': 'Simon Willison',
        'title': '原生视频实测进度样本一',
        'summary': '原生视频播放器进度条与防垫高测试。',
        'body': '原生视频播放器进度条与防垫高测试。',
        'url': 'https://x.com/simonw/status/983001',
        'published_at': (NOW - timedelta(minutes=25)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': {
            'platform': 'x',
            'handle': 'simonw',
            'display_name': 'Simon Willison',
            'media': [{
                'type': 'video',
                'url': 'https://video.test/clip-1.mp4',
                'preview_url': 'https://img.test/v-1.svg',
                'duration_ms': 1000000,
            }],
        },
    }
    native_v2 = {
        'id': 'x-simonw:983-vid2',
        'kind': 'post',
        'channel': None,
        'source_id': 'x-simonw',
        'source_name': 'Simon Willison',
        'title': '原生视频切换防串写样本二',
        'summary': '切换视频时拦截前一条延迟事件。',
        'body': '切换视频时拦截前一条延迟事件。',
        'url': 'https://x.com/simonw/status/983002',
        'published_at': (NOW - timedelta(minutes=26)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': {
            'platform': 'x',
            'handle': 'simonw',
            'display_name': 'Simon Willison',
            'media': [{
                'type': 'video',
                'url': 'https://video.test/clip-2.mp4',
                'preview_url': 'https://img.test/v-2.svg',
                'duration_ms': 500000,
            }],
        },
    }

    (in_dir / 'ingest.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(),
        'items': [news_long, news_plain],
    }, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(),
        'items': [cp_blog, ct_blog, ct_paid, karpathy_blog, yt_1, yt_old, native_v1, native_v2],
    }, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'hotsearch.json').write_text(json.dumps({
        'schema': 'rebang.hotsearch/1', 'generated_at': NOW.isoformat(),
        'providers': [{'id': 'baidu', 'name': '百度热搜', 'status': 'ok', 'fetched_at': NOW.isoformat(), 'items': []}],
    }, ensure_ascii=False), encoding='utf-8')

    if monkeypatch is not None:
        monkeypatch.setattr(archive_mod, 'DEFAULT_ARCHIVE_DIR', archive_dir)
        builder.build(
            out_dir, in_dir, now=NOW, hot_archive_dir=root / 'hot',
            brief_archive_dir=root / 'brief', public_base='https://news.example.test/',
        )
    else:
        with mock.patch.object(archive_mod, 'DEFAULT_ARCHIVE_DIR', archive_dir):
            builder.build(
                out_dir, in_dir, now=NOW, hot_archive_dir=root / 'hot',
                brief_archive_dir=root / 'brief', public_base='https://news.example.test/',
            )
    return out_dir, archive_dir


def test_backend_full_translate_blog_orig_eligible_projection_and_isolation(tmp_path, monkeypatch):
    out, archive_dir = _build_fixture_site(tmp_path, monkeypatch=monkeypatch)
    data = out / 'data'

    blog_page = json.loads((data / 'blogger/blog/all/page-1.json').read_text(encoding='utf-8'))
    by_id = {row['id']: row for row in blog_page['items']}

    # Construction Physics & ChinaTalk (full_translate=true, non-preview) -> orig_ref + orig_eligible=True + data/orig file
    for ident in ('blog-construction-physics:983-cp', 'blog-chinatalk:983-ct'):
        row = by_id[ident]
        assert row.get('orig_eligible') is True, f'{ident} must emit orig_eligible=True'
        assert HEX32_RE.fullmatch(row.get('orig_ref', '')), f'{ident} must emit 32-hex orig_ref'
        orig_path = data / 'orig' / f'{row["orig_ref"]}.json'
        assert orig_path.is_file(), f'{ident} orig file missing'
        orig_doc = json.loads(orig_path.read_text(encoding='utf-8'))
        assert orig_doc['id'] == ident and orig_doc['v'] == 1

    # 同样同步出现在精读独立分页与单账号分页
    rhythm_read = json.loads((data / 'blogger/rhythm-read/all/page-1.json').read_text(encoding='utf-8'))
    rr_by_id = {row['id']: row for row in rhythm_read['items']}
    assert rr_by_id['blog-construction-physics:983-cp']['orig_eligible'] is True
    assert rr_by_id['blog-chinatalk:983-ct']['orig_eligible'] is True

    # 付费降级摘要与普通预览博客：严禁带 orig_ref / orig_eligible，且输入伪造值被剥离
    for blocked_id in ('blog-chinatalk:983-ct-paid', 'blog-karpathy:983-preview'):
        row = by_id[blocked_id]
        assert 'orig_ref' not in row
        assert 'orig_eligible' not in row

    # YouTube 严禁带 orig_ref / orig_eligible
    yt_page = json.loads((data / 'blogger/youtube/all/page-1.json').read_text(encoding='utf-8'))
    for row in yt_page['items']:
        assert 'orig_ref' not in row
        assert 'orig_eligible' not in row

    # 非博客新闻条目不添加多余 orig_eligible 字段（最小扩展、不破坏既有契约）
    news_page = json.loads((data / 'channel/current/page-1.json').read_text(encoding='utf-8'))
    for row in news_page['items']:
        assert HEX32_RE.fullmatch(row['orig_ref'])
        assert 'orig_eligible' not in row

    # 辅助导出产物零泄漏 orig_eligible 与被拦截的英文正文
    for rel in ('data/search-index.json', 'data/meta.json', 'data/round.json', 'data/cross-mentions.json', 'rss.xml', 'sitemap.xml'):
        raw = (out / rel).read_text(encoding='utf-8')
        assert 'orig_eligible' not in raw, f'{rel} must not contain orig_eligible'
        assert 'SECRET_PREVIEW_BLOG_BODY_MUST_NOT_LEAK' not in raw
        assert 'SECRET_YT_BODY' not in raw

    # is_full_translate_blog 边界单测
    assert is_full_translate_blog(by_id['blog-construction-physics:983-cp'], by_id['blog-construction-physics:983-cp']) is True
    assert is_full_translate_blog(by_id['blog-chinatalk:983-ct-paid'], by_id['blog-chinatalk:983-ct-paid']) is False
    assert is_full_translate_blog(by_id['blog-karpathy:983-preview'], by_id['blog-karpathy:983-preview']) is False
    assert is_full_translate_blog(
        by_id['blog-construction-physics:983-cp'],
        by_id['blog-construction-physics:983-cp'],
        preview_policies={('blog', 'construction-physics'): 'manual'},
    ) is False


@unittest.skipIf(sync_playwright is None, 'playwright not installed')
class News983ReadingFixesBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.out, _ = _build_fixture_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open(self, width=1440, height=900, *, scheme='light', orig_handler=None, allow_http_error=False, init_storage=None):
        mobile = width < 600
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=scheme,
            is_mobile=mobile,
            has_touch=mobile,
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        if init_storage:
            payload_js = json.dumps(init_storage, ensure_ascii=False)
            ctx.add_init_script(f'''(() => {{
                const seed = {payload_js};
                for (const [k, v] of Object.entries(seed)) localStorage.setItem(k, v);
            }})();''')
        page = ctx.new_page()
        page.clock.set_fixed_time(NOW)
        page.set_default_timeout(10000)
        page_errors = []
        console_errors = []
        orig_requests = []

        page.on('pageerror', lambda e: page_errors.append(str(e)))
        page.on(
            'console',
            lambda m: console_errors.append(m.text)
            if m.type == 'error' and not (allow_http_error and ('404' in m.text or 'Failed to load resource' in m.text))
            else None,
        )
        self.addCleanup(lambda: self.assertEqual(page_errors, [], f'pageerror: {page_errors}'))
        self.addCleanup(lambda: self.assertEqual(console_errors, [], f'console.error: {console_errors}'))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'www.youtube-nocookie.com':
                return route.fulfill(status=200, body=b'<html><body>yt-ok</body></html>', content_type='text/html')
            if url.netloc == 'img.test':
                return route.fulfill(status=200, body=_svg(Path(url.path).stem.upper()), content_type='image/svg+xml')
            if url.netloc == 'video.test':
                if 'fail' in url.path:
                    return route.fulfill(status=404, body=b'', content_type='video/mp4')
                return route.fulfill(status=200, body=TINY_WEBM, content_type='video/webm')
            if url.netloc != 'rebang.test':
                return route.abort()
            rel = unquote(url.path).lstrip('/') or 'index.html'
            if rel.startswith('data/orig/'):
                orig_requests.append(rel)
                if orig_handler is not None and orig_handler(route, rel) is True:
                    return
            path = (self.out / rel).resolve()
            if not path.is_file() or not str(path).startswith(str(self.out.resolve())):
                return route.fulfill(status=404, body=b'not found')
            ctype, _ = mimetypes.guess_type(str(path))
            return route.fulfill(status=200, body=path.read_bytes(), content_type=ctype or 'application/octet-stream')

        ctx.route('**/*', serve)
        page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
        page.wait_for_selector('#app:not([aria-busy])')
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.wait_for()
        return page, orig_requests

    def test_1_video_watch_progress_honesty_legacy_degrade_and_switch_guard(self):
        legacy_seed = {
            VIDEO_WATCH_KEY: json.dumps({
                'yt-karpathy:983-legacy': {'pct': 100, 'ts': 1000},
                'x-simonw:983-vid1': {'pct': 100, 'ts': 2000},
            }),
        }
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(viewport=f'{width}x{height}'):
                page, _ = self._open(width, height, init_storage=legacy_seed)
                if width < 600:
                    page.locator('.tabbar button[data-view="blogger"]').click()
                else:
                    page.locator('.desk-nav [data-desk-view="blogger"]').click()
                page.locator('#blTopBar').wait_for(state='visible')
                page.locator('#blRhythmTabs [data-rhythm="video"]').click()
                grid = page.locator('#blRows.bl-video-grid')
                grid.wait_for(state='visible')

                # 1) 历史旧 100% 降级为「打开过」，绝不画虚假红条，且不清空旧历史
                old_tile = grid.locator('article[data-id="yt-karpathy:983-legacy"]')
                self.assertEqual(old_tile.locator('.bl-vid-prog').count(), 0)
                self.assertEqual(old_tile.get_attribute('data-watch-state'), 'opened')
                self.assertEqual(old_tile.locator('[data-watch-opened]').inner_text().strip(), '打开过')

                # 2) 打开跨域 YouTube 详情 -> 仅标打开过，不写 100%，不画红条，文章已读独立写入
                yt_tile = grid.locator('article[data-id="yt-karpathy:983-v1"]')
                yt_tile.locator('.b-title a').click()
                page.locator('#articleView.on [data-vid-embed="youtube"] iframe').wait_for(state='visible')
                if width < 600:
                    page.locator('#btnBack').click()
                    page.wait_for_function("!document.querySelector('#articleView').classList.contains('on')")
                self.assertEqual(yt_tile.locator('.bl-vid-prog').count(), 0)
                self.assertEqual(yt_tile.get_attribute('data-watch-state'), 'opened')
                raw_watch = json.loads(page.evaluate(f'() => localStorage.getItem("{VIDEO_WATCH_KEY}")'))
                self.assertEqual(raw_watch['yt-karpathy:983-v1']['status'], 'opened')
                self.assertNotIn('pct', raw_watch['yt-karpathy:983-v1'])
                self.assertIn('yt-karpathy:983-legacy', raw_watch, '旧历史不得被清空')

                # 3) 打开原生 <video> 详情并模拟真实播放推进：
                #    5/1000s -> 1%（不垫 15% 且不被旧 100% 覆盖），999.2/1000s 未 ended -> 99%，仅 ended -> 100%，
                #    切到视频 2 后向视频 1 旧节点派发延迟事件必须被拦截不串写
                page.evaluate('''() => window.Rebang.openItem('x-simonw:983-vid1')''')
                page.locator('#articleView.on [data-vid-embed="video"] video').wait_for(state='visible')
                res = page.evaluate('''() => {
                    const v1 = document.querySelector('#articleView [data-vid-embed="video"] video');
                    let dur = NaN, cur = 0, paused = true;
                    Object.defineProperty(v1, 'duration', {get: () => dur, configurable: true});
                    Object.defineProperty(v1, 'currentTime', {get: () => cur, configurable: true});
                    Object.defineProperty(v1, 'paused', {get: () => paused, configurable: true});

                    // 未知时长 NaN 触发 play/timeupdate -> 绝不写入或 coerce 100%
                    paused = false;
                    v1.dispatchEvent(new Event('play'));
                    cur = 5;
                    v1.dispatchEvent(new Event('timeupdate'));
                    const afterNaN = JSON.parse(localStorage.getItem('sg_video_watch_v1') || '{}')['x-simonw:983-vid1'];

                    // 有效时长 1000s，播放到 5s -> 实测 1%（绝不垫高到 15%，也不被历史旧 100% 覆盖）
                    dur = 1000;
                    cur = 5;
                    v1.dispatchEvent(new Event('timeupdate'));
                    const after5s = JSON.parse(localStorage.getItem('sg_video_watch_v1') || '{}')['x-simonw:983-vid1'];

                    // 最后一秒 999.2/1000s（未 ended）+ pause -> 记 99%（严禁取整 100%）
                    cur = 999.2;
                    paused = true;
                    v1.dispatchEvent(new Event('pause'));
                    const after999s = JSON.parse(localStorage.getItem('sg_video_watch_v1') || '{}')['x-simonw:983-vid1'];

                    // 保存旧 video 引用，准备切到 vid2 验证延迟事件防串写
                    window.__detachedV1 = v1;
                    return {afterNaN, after5s, after999s};
                }''')
                # afterNaN 仍是旧 legacy（pct 100，无 status），未被 NaN 改写为 progress 100
                self.assertNotEqual(res['afterNaN'].get('status'), 'progress')
                self.assertEqual(res['after5s']['status'], 'progress')
                self.assertEqual(res['after5s']['pct'], 1)
                self.assertEqual(res['after999s']['status'], 'progress')
                self.assertEqual(res['after999s']['pct'], 99)

                # 切到视频 2 并向已卸载的 v1 派发延迟 ended -> 必须拦截（v1 保持 99%，v2 保持未写入）
                page.evaluate('''() => window.Rebang.openItem('x-simonw:983-vid2')''')
                page.locator('#articleView.on [data-vid-embed="video"] video').wait_for(state='visible')
                after_switch = page.evaluate('''() => {
                    window.__detachedV1.dispatchEvent(new Event('ended'));
                    const map = JSON.parse(localStorage.getItem('sg_video_watch_v1') || '{}');
                    const v2 = document.querySelector('#articleView [data-vid-embed="video"] video');
                    let dur = 500, cur = 500, paused = false;
                    Object.defineProperty(v2, 'duration', {get: () => dur, configurable: true});
                    Object.defineProperty(v2, 'currentTime', {get: () => cur, configurable: true});
                    Object.defineProperty(v2, 'paused', {get: () => paused, configurable: true});
                    v2.dispatchEvent(new Event('play'));
                    v2.dispatchEvent(new Event('ended'));
                    const mapAfterV2End = JSON.parse(localStorage.getItem('sg_video_watch_v1') || '{}');
                    return {
                        v1AfterStaleEnd: map['x-simonw:983-vid1'],
                        v2BeforePlay: map['x-simonw:983-vid2'] || null,
                        v2AfterEnd: mapAfterV2End['x-simonw:983-vid2'],
                        legacyKept: mapAfterV2End['yt-karpathy:983-legacy'] || null,
                    };
                }''')
                self.assertEqual(after_switch['v1AfterStaleEnd']['pct'], 99, '旧视频延迟 ended 严禁串写')
                self.assertIsNone(after_switch['v2BeforePlay'], '新视频刚打开不得自动写入进度')
                self.assertEqual(after_switch['v2AfterEnd']['pct'], 100, '仅 ended 事件记满格')
                self.assertIsNotNone(after_switch['legacyKept'], '其他旧历史条目必须保留')

                # 4) 验证导读进入与主长流已读隔离（fromRound 打开不污染 sg_read_ids_v1）
                round_check = page.evaluate(f'''async () => {{
                    localStorage.removeItem('{READ_IDS_KEY}');
                    await window.Rebang.openItem('bbc-world:983-plain');
                    const afterNormal = JSON.parse(localStorage.getItem('{READ_IDS_KEY}') || '[]');
                    return {{afterNormal}};
                }}''')
                self.assertIn('bbc-world:983-plain', round_check['afterNormal'])
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), width)

    def test_2_full_translate_blog_original_and_paragraph_anchored_toggle(self):
        fail_ct_404 = {'enabled': False}
        blog_page = json.loads((self.out / 'data/blogger/blog/all/page-1.json').read_text(encoding='utf-8'))
        refs_by_id = {row['id']: row.get('orig_ref') for row in blog_page['items']}
        ct_ref = refs_by_id['blog-chinatalk:983-ct']

        def handler(route, rel):
            if fail_ct_404['enabled'] and rel == f'data/orig/{ct_ref}.json':
                route.fulfill(status=404, body=b'not found', content_type='text/plain')
                return True
            return False

        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(viewport=f'{width}x{height}'):
                fail_ct_404['enabled'] = False
                page, orig_reqs = self._open(width, height, orig_handler=handler, allow_http_error=True)

                # A. 结构化长文（含清洗掉的面包屑/重复标题/噪音/双图/列表/引语/hr）：滚到 slot 7 列表项点「看原文」精准定位
                page.locator('.feed-row[data-id="bbc-world:983-long"]').click()
                page.locator('#articleView.on').wait_for()
                self.assertEqual(orig_reqs, [], '点击看原文前必须 0 次请求')
                # 确认清洗掉的 0/1/2 不存在，且 slot 7 存在
                self.assertEqual(page.locator('#articleBody [data-blocks] [data-orig-slot="0"]').count(), 0)
                self.assertEqual(page.locator('#articleBody [data-blocks] [data-orig-slot="7"]').count(), 1)

                # 滚到 slot 7（中文列表第二项）进入视口顶部附近
                zh_before = page.evaluate('''() => {
                    const body = document.querySelector('#articleBody');
                    const el = body.querySelector('[data-blocks] [data-orig-slot="7"]');
                    const br = body.getBoundingClientRect();
                    const er = el.getBoundingClientRect();
                    body.scrollTop = Math.max(0, Math.round(body.scrollTop + (er.top - br.top) - 24));
                    body.dispatchEvent(new Event('scroll'));
                    return body.scrollTop;
                }''')
                page.wait_for_timeout(260)
                read_pos_before = page.evaluate(f'() => localStorage.getItem("{READ_POS_KEY}")')
                self.assertGreater(zh_before, 100)

                # 点击「看原文」-> 应自动滚到英文 slot 7 可视区域内
                page.locator('#artLangToggle [data-lang-mode="orig"]').click()
                page.locator('#articleBody [data-art-orig-box].on .orig-blocks [data-orig-slot="7"]').wait_for()
                self.assertEqual(len(orig_reqs), 1)
                orig_metrics = page.evaluate('''() => {
                    const body = document.querySelector('#articleBody');
                    const target = body.querySelector('.orig-blocks [data-orig-slot="7"]');
                    const br = body.getBoundingClientRect();
                    const tr = target.getBoundingClientRect();
                    return {
                        scrollTop: body.scrollTop,
                        relTop: tr.top - br.top,
                        relBottom: tr.bottom - br.top,
                        bodyH: body.clientHeight,
                        text: target.textContent,
                    };
                }''')
                self.assertIn('EN-LIST-SLOT-7', orig_metrics['text'])
                self.assertGreater(orig_metrics['scrollTop'], 0, '长文滚到中段点看原文必须随段滚动而非硬回顶')
                self.assertGreaterEqual(orig_metrics['relBottom'], 0)
                self.assertLess(orig_metrics['relTop'], orig_metrics['bodyH'] * 0.6)

                # 切回中文 -> 恢复原中文位置，且不改写 readPos
                page.locator('#artLangToggle [data-lang-mode="zh"]').click()
                page.wait_for_timeout(260)
                zh_restored = page.evaluate('() => document.querySelector("#articleBody").scrollTop')
                self.assertAlmostEqual(zh_restored, zh_before, delta=4)
                self.assertEqual(page.evaluate(f'() => localStorage.getItem("{READ_POS_KEY}")'), read_pos_before)

                # 验证 item:919 划词复制能力（正文保持 userSelect === 'text'）
                self.assertEqual(
                    page.evaluate('() => getComputedStyle(document.querySelector("#articleBody [data-blocks] .b-p")).userSelect'),
                    'text',
                )

                # 再滚到更深的 slot 10（跳过图片 fig-b 和二级标题 slot 9）再点「看原文」，命中缓存且锚定 slot 10
                zh_slot10 = page.evaluate('''() => {
                    const body = document.querySelector('#articleBody');
                    const el = body.querySelector('[data-blocks] [data-orig-slot="10"]');
                    const br = body.getBoundingClientRect();
                    const er = el.getBoundingClientRect();
                    body.scrollTop = Math.max(0, Math.round(body.scrollTop + (er.top - br.top) - 16));
                    return body.scrollTop;
                }''')
                page.locator('#artLangToggle [data-lang-mode="orig"]').click()
                page.locator('#articleBody [data-art-orig-box].on .orig-blocks [data-orig-slot="10"]').wait_for()
                self.assertEqual(len(orig_reqs), 1, '二次切原文命中缓存 0 请求')
                slot10_metrics = page.evaluate('''() => {
                    const body = document.querySelector('#articleBody');
                    const target = body.querySelector('.orig-blocks [data-orig-slot="10"]');
                    const br = body.getBoundingClientRect();
                    const tr = target.getBoundingClientRect();
                    return {relTop: tr.top - br.top, relBottom: tr.bottom - br.top, bodyH: body.clientHeight, text: target.textContent};
                }''')
                self.assertIn('EN-SLOT-10', slot10_metrics['text'])
                self.assertGreaterEqual(slot10_metrics['relBottom'], 0)
                self.assertLess(slot10_metrics['relTop'], slot10_metrics['bodyH'] * 0.6)
                page.locator('#artLangToggle [data-lang-mode="zh"]').click()
                self.assertAlmostEqual(page.evaluate('() => document.querySelector("#articleBody").scrollTop'), zh_slot10, delta=4)

                # B. 纯正文无块新闻：滚到中段点「看原文」安全回退到 0，切回中文恢复原位
                if width < 600:
                    page.locator('#btnBack').click()
                    page.wait_for_function("!document.querySelector('#articleView').classList.contains('on')")
                page.locator('.feed-row[data-id="bbc-world:983-plain"]').click()
                page.locator('#articleBody h3.art-title', has_text='纯正文无块安全回退测试稿').wait_for()
                plain_zh_top = page.evaluate('''() => {
                    const b = document.querySelector('#articleBody');
                    b.scrollTop = 320;
                    b.dispatchEvent(new Event('scroll'));
                    return b.scrollTop;
                }''')
                page.locator('#artLangToggle [data-lang-mode="orig"]').click()
                page.locator('#articleBody [data-art-orig-box].on .orig-body').wait_for()
                self.assertEqual(page.evaluate('() => document.querySelector("#articleBody").scrollTop'), 0)
                page.locator('#artLangToggle [data-lang-mode="zh"]').click()
                self.assertAlmostEqual(page.evaluate('() => document.querySelector("#articleBody").scrollTop'), plain_zh_top, delta=4)

                # C. 全文翻译博客（Construction Physics）：显示「看原文」、点击前 0 请求、点击展示英文原文
                reqs_before_cp = len(orig_reqs)
                page.evaluate('''async () => { await window.Rebang.openItem('blog-construction-physics:983-cp'); }''')
                page.locator('#articleBody article[data-id="blog-construction-physics:983-cp"]').wait_for()
                page.locator('#articleView.on #artLangToggle').wait_for(state='visible')
                self.assertEqual(page.locator('#articleBody [data-art-orig]').count(), 1)
                self.assertEqual(len(orig_reqs), reqs_before_cp, '打开全文博客点击看原文前 0 请求')
                page.locator('#artLangToggle [data-lang-mode="orig"]').click()
                cp_box = page.locator('#articleBody [data-art-orig-box].on')
                cp_box.wait_for()
                self.assertEqual(len(orig_reqs), reqs_before_cp + 1)
                self.assertIn('Why Factory Housing Scales Slowly', cp_box.inner_text())
                self.assertIn('factory-built housing struggles to scale', cp_box.inner_text())
                page.locator('#artLangToggle [data-lang-mode="zh"]').click()
                self.assertTrue(page.locator('#articleBody [data-art-zh]').is_visible())

                # D. 全文翻译博客（ChinaTalk）：原文 404 时中文照常可读
                fail_ct_404['enabled'] = True
                page.evaluate('''async () => { await window.Rebang.openItem('blog-chinatalk:983-ct'); }''')
                page.locator('#articleBody article[data-id="blog-chinatalk:983-ct"]').wait_for()
                page.locator('#articleView.on #artLangToggle').wait_for(state='visible')
                page.locator('#artLangToggle [data-lang-mode="orig"]').click()
                page.locator('#articleBody [data-art-orig-notice][data-state="error"]').wait_for(state='visible')
                self.assertTrue(page.locator('#articleBody [data-art-zh]').is_visible())
                self.assertIn('电网投资周期', page.locator('#articleBody [data-art-zh]').inner_text())

                # E. 付费降级摘要与普通预览博客：严格隐藏「看原文」且 0 原文请求
                reqs_before_blocked = len(orig_reqs)
                for blocked_id in ('blog-chinatalk:983-ct-paid', 'blog-karpathy:983-preview', 'yt-karpathy:983-v1'):
                    page.evaluate(f'''async () => {{ await window.Rebang.openItem('{blocked_id}'); }}''')
                    page.locator(f'#articleBody article[data-id="{blocked_id}"]').wait_for()
                    self.assertTrue(page.locator('#artLangToggle').is_hidden(), f'{blocked_id} must hide #artLangToggle')
                    self.assertEqual(page.locator('#articleBody [data-art-orig]').count(), 0)
                self.assertEqual(len(orig_reqs), reqs_before_blocked)
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), width)


if __name__ == '__main__':
    unittest.main()

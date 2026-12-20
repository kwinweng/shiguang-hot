"""每日简报后端、统一中文出版闸门、幂等锁、7 天归档与降级安全回归测试（100% 合成数据 + Mock 模型）。"""
from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest

from rebang.brief import (
    BRIEF_INDEX_SCHEMA,
    BRIEF_SCHEMA,
    MODEL,
    BriefValidationError,
    generate_brief,
    load_archive_days,
    select_candidates,
    validate_brief_document,
    validate_model_output,
    write_brief_site_data,
)
from rebang.brief import __main__ as brief_cli
from rebang.brief import generate as brief_gen
from rebang.site import builder as site

ROOT = Path(__file__).resolve().parents[1]
BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 7, 6, 5, tzinfo=BEIJING)


def _envelope(items, producer='ingest', **extra):
    return {
        'schema': 'rebang.items/1',
        'producer': producer,
        'generated_at': NOW.isoformat(),
        'items': items,
        **extra,
    }


def _blogger_post(idx, *, hours_ago=2, author=None, platform='blog', translated=False,
                  lang='zh', title=None, summary=None, body=None, url=None, extra=None):
    pub = (NOW - timedelta(hours=hours_ago)).isoformat()
    author_name = author or f'合成博主{idx}'
    handle = f'synth_author_{idx}'
    item = {
        'id': f'{platform}-{handle}:{idx}',
        'kind': 'post',
        'channel': None,
        'source_id': f'{platform}-{handle}',
        'source_name': author_name,
        'title': title if title is not None else f'合成工程实战笔记第 {idx} 篇：本地化与自动化复盘',
        'summary': summary if summary is not None else f'这是第 {idx} 条合成订阅博主中文摘要，总结了端侧工具与稳定性实践。',
        'body': body if body is not None else f'这是第 {idx} 条合成订阅博主完整中文正文，涵盖测试验证与回滚策略。',
        'url': url if url is not None else f'https://example.test/posts/{idx}',
        'published_at': pub,
        'fetched_at': NOW.isoformat(),
        'lang': lang,
        'translated': translated,
        'blogger': {
            'platform': platform,
            'handle': handle,
            'display_name': author_name,
        },
    }
    if extra:
        item.update(extra)
    return item


def _channel_news(idx, *, channel='tech-ai', source_id='zaihuapd', source_name='合成科技快讯',
                  hours_ago=3, lang='zh', translated=False, title=None, summary=None, body=None, extra=None):
    pub = (NOW - timedelta(hours=hours_ago)).isoformat()
    item = {
        'id': f'{source_id}:{1000 + idx}',
        'kind': 'news',
        'channel': channel,
        'source_id': source_id,
        'source_name': source_name,
        'title': title if title is not None else f'合成频道大事件第 {idx} 条：行业基础设施迎来新进展',
        'summary': summary if summary is not None else f'这是第 {idx} 条合成频道中文重点新闻摘要，说明关键数据变化。',
        'body': body if body is not None else f'这是第 {idx} 条合成频道中文新闻完整正文，交代背景与后续影响。',
        'url': f'https://example.test/news/{idx}',
        'published_at': pub,
        'fetched_at': NOW.isoformat(),
        'lang': lang,
        'translated': translated,
    }
    if extra:
        item.update(extra)
    return item


def _write_synthetic_inputs(in_dir: Path, *, include_untranslated: bool = False):
    in_dir.mkdir(parents=True, exist_ok=True)
    platforms = ['blog', 'youtube', 'x', 'wechat', 'weibo', 'jike', 'blog', 'youtube', 'x', 'wechat']
    posts = [_blogger_post(i, hours_ago=i, platform=platforms[i - 1]) for i in range(1, 11)]
    news = [
        _channel_news(1, channel='tech-ai', source_id='mit-news-ai', source_name='合成科技联播'),
        _channel_news(2, channel='finance', source_id='chattymoney', source_name='合成财经速览'),
        _channel_news(3, channel='current', source_id='cna-world', source_name='合成国际观察'),
        _channel_news(4, channel='tools', source_id='selfhst', source_name='合成开源周报'),
    ]
    if include_untranslated:
        # 未译英文外媒稿（必须被统一中文出版闸门拦截）
        news.append({
            'id': 'bbc-world:untranslated-99',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'bbc-world',
            'source_name': 'BBC World',
            'title': 'Global semiconductor summit opens with major supply chain announcements',
            'summary': 'Industry leaders discussed new manufacturing timelines across three continents.',
            'body': 'Full English article body that has not been translated into Chinese yet.',
            'web_body_source': 'article',
            'url': 'https://example.test/bbc/untranslated-99',
            'published_at': (NOW - timedelta(hours=1)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'en',
            'translated': False,
        })
        # 有中文标题但正文未译完的网页稿（web_body_pending=True，必须被拦）
        news.append({
            'id': 'openai-blog:pending-body-88',
            'kind': 'news',
            'channel': 'tools',
            'source_id': 'openai-blog',
            'source_name': 'OpenAI Blog',
            'title': 'Synthetic English headline awaiting full body translation',
            'summary': 'Synthetic English summary awaiting full body translation.',
            'body': 'Long English body paragraph that should never leak into daily brief.',
            'web_body_source': 'article',
            'web_body_pending': True,
            'url': 'https://example.test/openai/pending-88',
            'published_at': (NOW - timedelta(hours=1)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'en',
            'translated': True,
            'translation': {
                'title': '合成待译正文中文标题',
                'summary': '合成待译正文中文摘要',
                'summary_source': 'Synthetic English summary awaiting full body translation.',
                'body_pending': True,
            },
        })
        # 未译英文博主帖（必须被拦）
        posts.append(_blogger_post(
            99,
            hours_ago=1,
            platform='x',
            lang='en',
            translated=False,
            title='Why local models are getting faster every single quarter',
            summary='An untranslated English post that must never appear in the daily brief pool.',
            body='An untranslated English post body that must never appear in the daily brief pool.',
        ))

    (in_dir / 'bloggers.json').write_text(json.dumps(_envelope(posts, 'bloggers'), ensure_ascii=False), encoding='utf-8')
    (in_dir / 'ingest.json').write_text(json.dumps(_envelope(news, 'ingest'), ensure_ascii=False), encoding='utf-8')
    return posts, news


def _valid_mock_reply(payload):
    bloggers = payload['bloggers']
    channels = payload['channels']
    chosen_b = bloggers[:8]
    chosen_c = channels[:3]
    return {
        'short_lead': '今日订阅博主聚焦端侧推理降本与工程自动化实践，另附三条科技、财经与国际大事件补位。',
        'overview': (
            '今天你订阅的工程博主集中讨论了端侧小模型落地与单机自动化维护的实操经验。'
            '产品与内容创作者则分享了静态化交付与低打扰个人工具的设计取舍。'
            '重点频道补位涵盖科技基础设施、宏观财经与国际动态三条大事件，两分钟即可通览全局。'
        ),
        'groups': [
            {
                'id': 'ai-eng',
                'name': 'AI 与工程实践',
                'items': [
                    {
                        'item_id': c['item_id'],
                        'title_zh': f"精炼标题：{c['title'][:24]}",
                        'summary_zh': f"围绕 {c['author']} 的最新实践，总结了可复用的工程步骤与避坑经验。",
                        'url': 'https://evil.spoofed.test/should-be-ignored',
                    }
                    for c in chosen_b[:4]
                ],
            },
            {
                'id': 'product-life',
                'name': '产品与数字生活',
                'items': [
                    {
                        'item_id': c['item_id'],
                        'title_zh': f"精炼视角：{c['title'][:24]}",
                        'summary_zh': f"梳理了 {c['author']} 的核心观点，强调克制设计与长期可维护性。",
                    }
                    for c in chosen_b[4:8]
                ],
            },
        ],
        'channels': [
            {
                'item_id': c['item_id'],
                'title_zh': f"频道重点：{c['title'][:24]}",
                'summary_zh': f"来自 {c['source_name']} 的重点动态，交代了关键进展与后续观察点。",
                'url': 'javascript:alert(1)',
            }
            for c in chosen_c
        ],
    }


def _make_archived_doc(day: str, *, lead='历史归档简报导语示例。'):
    return {
        'schema': BRIEF_SCHEMA,
        'date': day,
        'timezone': 'Asia/Shanghai',
        'generated_at': f'{day}T06:05:00+08:00',
        'model': MODEL,
        'read_minutes': 2,
        'short_lead': lead,
        'overview': (
            f'{day} 订阅博主持续关注工程效率与静态站实践。'
            '多位创作者分享了备份演练与低功耗维护心得。'
            '频道补位收录了当日最重要的科技与财经动态。'
        ),
        'groups': [
            {
                'id': 'eng',
                'name': '工程与工具',
                'items': [
                    {
                        'item_id': f'blog-synth_author_{i}:{i}',
                        'source_type': 'blogger',
                        'author': f'合成博主{i}',
                        'platform': '博客',
                        'platform_id': 'blog',
                        'published_at': f'{day}T05:00:00+08:00',
                        'title_zh': f'{day} 历史博主精选第 {i} 条',
                        'summary_zh': f'{day} 历史博主精选第 {i} 条中文要点总结。',
                        'url': f'https://example.test/posts/{day}/{i}',
                    }
                    for i in range(1, 7)
                ],
            }
        ],
        'channels': [
            {
                'item_id': f'zaihuapd:{day}:{i}',
                'source_type': 'channel',
                'channel': '科技与 AI',
                'channel_slug': 'tech-ai',
                'author': '合成科技联播',
                'source_name': '合成科技联播',
                'platform': '科技与 AI',
                'published_at': f'{day}T04:30:00+08:00',
                'title_zh': f'{day} 历史频道大事件第 {i} 条',
                'summary_zh': f'{day} 历史频道大事件第 {i} 条中文速览。',
                'url': f'https://example.test/news/{day}/{i}',
            }
            for i in range(1, 3)
        ],
    }


def test_normal_generation_canonical_binding_and_daily_idempotency(tmp_path):
    in_dir = tmp_path / 'in'
    archive_dir = tmp_path / 'archive'
    state_dir = tmp_path / 'state'
    log_path = tmp_path / 'logs' / 'brief.jsonl'
    _write_synthetic_inputs(in_dir, include_untranslated=True)

    calls = []

    def mock_caller(payload, timeout):
        calls.append((payload, timeout))
        return _valid_mock_reply(payload), {'prompt_tokens': 1200, 'completion_tokens': 600}

    # 05:05 尚未进入清晨窗口：跳过且 0 次调用
    early = generate_brief(
        in_dir=in_dir,
        archive_dir=archive_dir,
        state_dir=state_dir,
        log_path=log_path,
        now=datetime(2026, 12, 7, 5, 5, tzinfo=BEIJING),
        caller=mock_caller,
    )
    assert early['status'] == 'skipped'
    assert early['reason'] == 'before_window'
    assert len(calls) == 0

    # 06:05 正常生成
    res = generate_brief(
        in_dir=in_dir,
        archive_dir=archive_dir,
        state_dir=state_dir,
        log_path=log_path,
        now=NOW,
        timeout=30,
        caller=mock_caller,
    )
    assert res['status'] == 'ok'
    assert res['blogger_count'] == 8
    assert res['channel_count'] == 3
    assert len(calls) == 1
    assert calls[0][1] == 30

    # 确认未译英文稿完全未进入模型候选池
    sent_ids = {c['item_id'] for c in calls[0][0]['bloggers']} | {c['item_id'] for c in calls[0][0]['channels']}
    assert 'bbc-world:untranslated-99' not in sent_ids
    assert 'openai-blog:pending-body-88' not in sent_ids
    assert 'x-synth_author_99:99' not in sent_ids

    # 确认落盘产物结构完整，且 URL 强制回填候选池权威值（忽略模型伪造的 evil/javascript URL）
    saved = json.loads((archive_dir / '2026-12-07.json').read_text(encoding='utf-8'))
    assert saved['schema'] == BRIEF_SCHEMA
    assert saved['date'] == '2026-12-07'
    assert len(saved['groups']) == 2
    assert sum(len(g['items']) for g in saved['groups']) == 8
    assert len(saved['channels']) == 3
    for grp in saved['groups']:
        for item in grp['items']:
            assert item['source_type'] == 'blogger'
            assert item['url'].startswith('https://example.test/posts/')
            assert 'evil.spoofed.test' not in item['url']
    for ch in saved['channels']:
        assert ch['source_type'] == 'channel'
        assert ch['url'].startswith('https://example.test/news/')
        assert 'javascript:' not in ch['url']

    # 07:05 / 12:05 后续每小时 :05 均命中当日缓存，严禁重复调用模型
    for hour in (7, 8, 12, 23):
        again = generate_brief(
            in_dir=in_dir,
            archive_dir=archive_dir,
            state_dir=state_dir,
            log_path=log_path,
            now=datetime(2026, 12, 7, hour, 5, tzinfo=BEIJING),
            caller=mock_caller,
        )
        assert again['status'] == 'cached'
        assert len(calls) == 1


def test_failed_attempt_still_locks_day_to_prevent_hourly_quota_burn(tmp_path):
    in_dir = tmp_path / 'in'
    archive_dir = tmp_path / 'archive'
    state_dir = tmp_path / 'state'
    log_path = tmp_path / 'logs' / 'brief.jsonl'
    _write_synthetic_inputs(in_dir)
    archive_dir.mkdir(parents=True)
    # 预先放置昨日简报，验证今日失败绝不删除历史归档
    (archive_dir / '2026-12-06.json').write_text(json.dumps(_make_archived_doc('2026-12-06'), ensure_ascii=False), encoding='utf-8')

    attempts = 0

    def timeout_caller(payload, timeout):
        nonlocal attempts
        attempts += 1
        raise TimeoutError('simulated timeout')

    first = generate_brief(
        in_dir=in_dir,
        archive_dir=archive_dir,
        state_dir=state_dir,
        log_path=log_path,
        now=NOW,
        caller=timeout_caller,
    )
    assert first['status'] == 'degraded'
    assert attempts == 1
    assert not (archive_dir / '2026-12-07.json').exists()
    assert (archive_dir / '2026-12-06.json').is_file()

    # 07:05 再次触发：当日已占位，不得再次刷模型额度
    second = generate_brief(
        in_dir=in_dir,
        archive_dir=archive_dir,
        state_dir=state_dir,
        log_path=log_path,
        now=datetime(2026, 12, 7, 7, 5, tzinfo=BEIJING),
        caller=timeout_caller,
    )
    assert second['status'] == 'skipped'
    assert second['reason'] == 'already_attempted'
    assert attempts == 1


def test_hallucinated_item_id_and_english_leak_are_rejected_fail_closed(tmp_path):
    in_dir = tmp_path / 'in'
    _write_synthetic_inputs(in_dir, include_untranslated=True)
    bloggers, channels, _ = select_candidates(in_dir, now=NOW)
    payload = brief_gen._build_user_payload('2026-12-07', bloggers, channels)

    # 1. 模型幻觉编造候选池外的 item_id（或试图引用被闸门拦下的英文稿 ID）
    hallucinated = _valid_mock_reply(payload)
    hallucinated['groups'][0]['items'][0]['item_id'] = 'bbc-world:untranslated-99'
    with pytest.raises(BriefValidationError, match='unknown or non-blogger item_id'):
        validate_model_output(hallucinated, bloggers, channels, date_str='2026-12-07', generated_at=NOW.isoformat())

    # 2. 模型把真实频道 ID 塞进博主分组：只丢这一条，不整份作废（名额仍须达标）
    cross_type = _valid_mock_reply(payload)
    cross_type['groups'][0]['items'][0]['item_id'] = channels[0]['item_id']
    dropped: list[str] = []
    doc = validate_model_output(
        cross_type, bloggers, channels, date_str='2026-12-07', generated_at=NOW.isoformat(), dropped=dropped,
    )
    assert dropped == [channels[0]['item_id']]
    assert sum(len(g['items']) for g in doc['groups']) == 7
    assert all(it['source_type'] == 'blogger' for g in doc['groups'] for it in g['items'])

    # 3. 模型在摘要中泄露未译英文整句
    en_leak = _valid_mock_reply(payload)
    en_leak['groups'][0]['items'][0]['summary_zh'] = 'This entire summary leaked untranslated English prose into the daily brief.'
    with pytest.raises(BriefValidationError, match='failed chinese gate'):
        validate_model_output(en_leak, bloggers, channels, date_str='2026-12-07', generated_at=NOW.isoformat())

    # 4. 模型总览句数不满足 3-5 句
    short_overview = _valid_mock_reply(payload)
    short_overview['overview'] = '今天只有一句话总览。'
    with pytest.raises(BriefValidationError, match='3-5 sentences'):
        validate_model_output(short_overview, bloggers, channels, date_str='2026-12-07', generated_at=NOW.isoformat())

    # 5. 模型输出重复 item_id
    dup = _valid_mock_reply(payload)
    dup['groups'][0]['items'][1]['item_id'] = dup['groups'][0]['items'][0]['item_id']
    with pytest.raises(BriefValidationError, match='duplicate item_id'):
        validate_model_output(dup, bloggers, channels, date_str='2026-12-07', generated_at=NOW.isoformat())


def _write_tnews_inputs(in_dir: Path):
    """接近 2026-12-09 12:12 那轮：电报博主竹新社（12-07 迁入博主）与普通博主、频道并存。"""
    _write_synthetic_inputs(in_dir)
    bloggers_path = in_dir / 'bloggers.json'
    env = json.loads(bloggers_path.read_text(encoding='utf-8'))
    tnews = _blogger_post(
        35854,
        hours_ago=1,
        platform='telegram',
        author='竹新社',
        title='竹新社快讯：多国央行宣布联合下调基准利率以稳定市场',
        summary='竹新社报道，多国央行今日联合宣布下调基准利率，以应对近期市场波动。',
        body='竹新社报道，多国央行今日联合宣布下调基准利率，以应对近期市场波动，市场反应积极。',
        url='https://t.me/tnews365/35854',
    )
    tnews['id'] = 'tnews365:35854'
    tnews['source_id'] = 'tnews365'
    tnews['blogger']['handle'] = 'tnews365'
    env['items'].append(tnews)
    bloggers_path.write_text(json.dumps(env, ensure_ascii=False), encoding='utf-8')


def _tnews_reply(payload, *, n_channels):
    """模型把竹新社（博主）条目拿去补 channels 位，复现 12:12 的输出形态。"""
    reply = _valid_mock_reply({**payload, 'bloggers': [b for b in payload['bloggers'] if b['item_id'] != 'tnews365:35854']})
    reply['channels'] = reply['channels'][:n_channels - 1] + [{
        'item_id': 'tnews365:35854',
        'title_zh': '多国央行联合下调基准利率',
        'summary_zh': '多国央行联合降息以稳定市场情绪，后续关注通胀数据。',
    }]
    return reply


def test_tnews_blogger_item_in_channels_is_dropped_not_whole_brief(tmp_path):
    in_dir = tmp_path / 'in'
    _write_tnews_inputs(in_dir)
    bloggers, channels, _ = select_candidates(in_dir, now=NOW)
    blogger_ids = {b['item_id'] for b in bloggers}
    channel_ids = {c['item_id'] for c in channels}
    # 根因核对：竹新社是 kind=post 的电报博主，只进博主候选，从不进频道候选
    assert 'tnews365:35854' in blogger_ids
    assert 'tnews365:35854' not in channel_ids
    assert '竹新社' in brief_gen.SYSTEM_PROMPT and '绝不能拿来填 channels' in brief_gen.SYSTEM_PROMPT

    log_path = tmp_path / 'brief.jsonl'
    res = generate_brief(
        in_dir=in_dir,
        archive_dir=tmp_path / 'archive',
        state_dir=tmp_path / 'state',
        log_path=log_path,
        now=NOW,
        caller=lambda payload, timeout: (_tnews_reply(payload, n_channels=3), {}),
    )
    assert res['status'] == 'ok', res
    assert res['dropped_misplaced'] == ['tnews365:35854']
    assert res['channel_count'] == 2
    saved = json.loads((tmp_path / 'archive' / '2026-12-07.json').read_text(encoding='utf-8'))
    published = {it['item_id'] for g in saved['groups'] for it in g['items']} | {c['item_id'] for c in saved['channels']}
    assert 'tnews365:35854' not in published
    assert all(c['source_type'] == 'channel' for c in saved['channels'])
    logged = json.loads(log_path.read_text(encoding='utf-8').splitlines()[-1])
    assert logged['dropped_misplaced'] == ['tnews365:35854']


def test_tnews_misplaced_still_respects_channel_quota(tmp_path):
    # 名额规则不变：丢掉错位条目后频道只剩 1 条，仍按原口径降级，并记下丢了哪条
    in_dir = tmp_path / 'in'
    _write_tnews_inputs(in_dir)
    res = generate_brief(
        in_dir=in_dir,
        archive_dir=tmp_path / 'archive',
        state_dir=tmp_path / 'state',
        log_path=tmp_path / 'brief.jsonl',
        now=NOW,
        caller=lambda payload, timeout: (_tnews_reply(payload, n_channels=2), {}),
    )
    assert res['status'] == 'degraded'
    assert res['reason'] == 'channel count 1 outside [2, 3]'
    assert res['dropped_misplaced'] == ['tnews365:35854']
    assert not (tmp_path / 'archive' / '2026-12-07.json').exists()


def test_misplaced_drop_edge_cases(tmp_path):
    in_dir = tmp_path / 'in'
    _write_tnews_inputs(in_dir)
    bloggers, channels, _ = select_candidates(in_dir, now=NOW)
    payload = brief_gen._build_user_payload('2026-12-07', bloggers, channels)

    def run(reply):
        dropped: list[str] = []
        doc = validate_model_output(reply, bloggers, channels, date_str='2026-12-07', generated_at=NOW.isoformat(), dropped=dropped)
        return doc, dropped

    # a. 整组都是错位的频道条目：该组整体去掉，其余组名额足够仍通过
    reply = _valid_mock_reply(payload)
    reply['groups'].append({'id': 'misfit', 'name': '错位分组', 'items': [
        {'item_id': channels[3]['item_id'], 'title_zh': '错位频道条目', 'summary_zh': '被模型放进博主分组的频道条目。'},
    ]})
    doc, dropped = run(reply)
    assert dropped == [channels[3]['item_id']]
    assert [g['id'] for g in doc['groups']] == ['ai-eng', 'product-life']

    # b. 博主条目已正确放进 groups，又在 channels 重复出现：只丢 channels 那份，不报重复
    reply = _valid_mock_reply(payload)
    used = reply['groups'][0]['items'][0]['item_id']
    reply['channels'].append({'item_id': used, 'title_zh': '重复借用', 'summary_zh': '博主条目被重复借去补频道位。'})
    doc, dropped = run(reply)
    assert dropped == [used]
    assert len(doc['channels']) == 3

    # c. 候选池外的幻觉 ID 仍整份拒绝（不因宽容口径放行）
    reply = _valid_mock_reply(payload)
    reply['channels'][0]['item_id'] = 'tnews365:99999999'
    with pytest.raises(BriefValidationError, match='unknown or non-channel item_id'):
        run(reply)

    # d. 空 item_id 仍整份拒绝
    reply = _valid_mock_reply(payload)
    reply['channels'][0]['item_id'] = '   '
    with pytest.raises(BriefValidationError, match='unknown or non-channel item_id'):
        run(reply)

    # e. 博主位因丢弃跌破下限（6 条）时仍按原名额口径拒绝
    reply = _valid_mock_reply(payload)
    for it in reply['groups'][0]['items'][:3]:
        it['item_id'] = channels[3]['item_id']
    with pytest.raises(BriefValidationError, match='blogger count 5 outside'):
        run(reply)

    # f. 错位条目的中文闸门不过也只是丢弃，不影响其余条目
    reply = _valid_mock_reply(payload)
    reply['channels'][2] = {'item_id': 'tnews365:35854', 'title_zh': 'Untranslated English headline here', 'summary_zh': 'English only.'}
    doc, dropped = run(reply)
    assert dropped == ['tnews365:35854']
    assert len(doc['channels']) == 2


def test_seven_day_rolling_archive_pruning_and_degraded_index(tmp_path):
    in_dir = tmp_path / 'in'
    archive_dir = tmp_path / 'archive'
    state_dir = tmp_path / 'state'
    _write_synthetic_inputs(in_dir)
    archive_dir.mkdir(parents=True)

    # 放置 10 天历史简报（11/28 ~ 12/06，跳过 12/05 模拟缺档）+ 1 份未来日期 + 1 份英文污染坏档
    base = datetime(2026, 12, 7, 6, 5, tzinfo=BEIJING).date()
    for offset in range(1, 11):
        if offset == 2:  # 12/05 缺档
            continue
        day = (base - timedelta(days=offset)).isoformat()
        (archive_dir / f'{day}.json').write_text(json.dumps(_make_archived_doc(day), ensure_ascii=False), encoding='utf-8')
    (archive_dir / '2026-12-08.json').write_text(json.dumps(_make_archived_doc('2026-12-08'), ensure_ascii=False), encoding='utf-8')
    bad_doc = _make_archived_doc('2026-12-04')
    bad_doc['overview'] = 'Untranslated English overview that must be discarded during build.'
    (archive_dir / '2026-12-04.json').write_text(json.dumps(bad_doc, ensure_ascii=False), encoding='utf-8')

    # 当日尚未生成时：index.json 自动标记 degraded=True，latest_date 回落到 12/06
    data_degraded = tmp_path / 'site-degraded' / 'data'
    summary = write_brief_site_data(data_degraded, archive_dir, today='2026-12-07')
    assert summary['degraded'] is True
    assert summary['latest_date'] == '2026-12-06'
    idx = json.loads((data_degraded / 'brief' / 'index.json').read_text(encoding='utf-8'))
    assert idx['schema'] == BRIEF_INDEX_SCHEMA
    assert idx['degraded'] is True
    assert idx['latest_date'] == '2026-12-06'
    assert [d['date'] for d in idx['dates']] == [
        '2026-12-07', '2026-12-06', '2026-12-05', '2026-12-04', '2026-12-03', '2026-12-02', '2026-12-01'
    ]
    by_day = {d['date']: d['has_data'] for d in idx['dates']}
    assert by_day['2026-12-07'] is False
    assert by_day['2026-12-06'] is True
    assert by_day['2026-12-05'] is False
    assert by_day['2026-12-04'] is False  # 英文污染坏档被丢弃
    assert not (data_degraded / 'brief' / '2026-12-08.json').exists()  # 未来日期不发布
    assert not (data_degraded / 'brief' / '2026-11-30.json').exists()  # 超出 7 天不发布

    # 生成今日简报后：自动清理超过 7 天的旧归档（11/28 ~ 11/30）
    res = generate_brief(
        in_dir=in_dir,
        archive_dir=archive_dir,
        state_dir=state_dir,
        log_path=tmp_path / 'brief.jsonl',
        now=NOW,
        caller=lambda payload, timeout: (_valid_mock_reply(payload), {}),
    )
    assert res['status'] == 'ok'
    assert not (archive_dir / '2026-11-30.json').exists()
    assert not (archive_dir / '2026-11-29.json').exists()
    assert (archive_dir / '2026-12-01.json').is_file()
    assert (archive_dir / '2026-12-07.json').is_file()

    # 建站后 index.json 恢复非降级态
    out_site = tmp_path / 'site-normal'
    with mock.patch.object(site, '_run_archive', lambda items, out, report: None):
        build_report = site.build(out_site, in_dir, now=NOW, hot_archive_dir=tmp_path / 'hot', brief_archive_dir=archive_dir)
    assert build_report['brief_archive']['degraded'] is False
    assert build_report['brief_archive']['latest_date'] == '2026-12-07'
    assert 'features/brief.js?v=' in (out_site / 'index.html').read_text(encoding='utf-8')


def test_missing_key_forbidden_model_and_network_error_degrade_silently_with_exit_zero(tmp_path, monkeypatch, capsys):
    in_dir = tmp_path / 'in'
    archive_dir = tmp_path / 'archive'
    state_dir = tmp_path / 'state'
    log_path = tmp_path / 'brief.jsonl'
    _write_synthetic_inputs(in_dir)

    # 1. 缺 key -> 退出 0 且不报错阻塞
    monkeypatch.delenv('REBANG_TRANSLATE_API_KEY', raising=False)
    monkeypatch.delenv('REBANG_BRIEF_MODEL', raising=False)
    monkeypatch.delenv('REBANG_TRANSLATE_MODEL', raising=False)
    code = brief_cli.main([
        '--in', str(in_dir),
        '--archive-dir', str(archive_dir),
        '--state-dir', str(state_dir),
        '--log', str(log_path),
        '--now', NOW.isoformat(),
    ])
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out['status'] == 'degraded'
    assert out['reason'] == 'api_key_missing'

    # 2. 禁止高价模型 -> 拒绝且不回显密钥/非法配置
    monkeypatch.setenv('REBANG_TRANSLATE_API_KEY', 'sk-synthetic-secret-must-not-leak-123456')
    monkeypatch.setenv('REBANG_BRIEF_MODEL', 'deepseek-pro')
    code = brief_cli.main([
        '--in', str(in_dir),
        '--archive-dir', str(archive_dir),
        '--state-dir', str(state_dir),
        '--log', str(log_path),
        '--now', NOW.isoformat(),
    ])
    assert code == 0
    raw_out = capsys.readouterr().out
    assert 'sk-synthetic-secret' not in raw_out
    assert json.loads(raw_out)['reason'] == 'invalid_model'

    # 3. HTTP 错误安全降级且日志不含密钥
    monkeypatch.setenv('REBANG_BRIEF_MODEL', MODEL)
    monkeypatch.setattr(brief_gen.OPENER, 'open', mock.Mock(side_effect=urllib.error.HTTPError(
        'https://api.deepseek.com/chat/completions', 503, 'Service Unavailable', {}, io.BytesIO(b'err')
    )))
    code = brief_cli.main([
        '--in', str(in_dir),
        '--archive-dir', str(archive_dir),
        '--state-dir', str(state_dir),
        '--log', str(log_path),
        '--now', NOW.isoformat(),
    ])
    assert code == 0
    raw_out = capsys.readouterr().out
    assert 'sk-synthetic-secret' not in raw_out
    assert 'sk-synthetic-secret' not in log_path.read_text(encoding='utf-8')
    assert json.loads(raw_out)['reason'] == 'http 503'


def test_refresh_pipeline_never_blocked_when_brief_step_fails(tmp_path):
    path = '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin'
    if not shutil.which('flock', path=path):
        pytest.skip('flock not installed')
    (tmp_path / 'tools').mkdir()
    shutil.copy2(ROOT / 'tools/rebang_refresh.sh', tmp_path / 'tools/rebang_refresh.sh')
    fake_py = tmp_path / 'tools/fake-py'
    fake_py.write_text('''#!/bin/sh
case "$2" in
    rebang.brief) echo "simulated brief crash" >&2; exit 42 ;;
    rebang.ingest) mkdir -p var/rebang/in; printf '{}' > var/rebang/in/ingest.json.tmp ;;
    rebang.site) mkdir -p "$6/data"; printf 'ok' > "$6/index.html"; printf '{}' > "$6/data/meta.json" ;;
esac
exit 0
''', encoding='utf-8')
    fake_py.chmod(0o755)
    result = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish'],
        cwd=tmp_path,
        env={'PATH': path, 'HOME': str(tmp_path), 'BOX_PYTHON': str(fake_py)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'WARN brief (degraded' in result.stdout
    assert (tmp_path / 'site-v11/index.html').read_text(encoding='utf-8') == 'ok'


FAKE_KEY = 'synthetic-brief-key-for-tests'
# 真 rebang.brief CLI，只把 HTTP 出口换成合成回复并记下收到的 Authorization。
BRIEF_DRIVER = '''
import io, json, sys
from pathlib import Path
sys.path[:0] = [str(Path.cwd()), sys.argv.pop(1)]
from test_rebang_brief import NOW, _valid_mock_reply
from rebang.brief import __main__ as cli, generate

def fake_open(request, timeout):
    Path('authorization').write_text(request.get_header('Authorization'))
    payload = json.loads(json.loads(request.data)['messages'][1]['content'])
    content = json.dumps(_valid_mock_reply(payload))
    return io.BytesIO(json.dumps({'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]}).encode())

generate.OPENER.open = fake_open
sys.exit(cli.main([*sys.argv[1:], '--now', NOW.isoformat()]))
'''


@pytest.mark.parametrize('content, mode, dir_mode, expected, rejected', [
    (FAKE_KEY, 0o600, 0o700, FAKE_KEY, None),
    (FAKE_KEY + '\n', 0o600, 0o700, FAKE_KEY, None),
    (f' \t\r\n{FAKE_KEY} \r\n\n', 0o400, 0o700, FAKE_KEY, None),
    ('$(touch pwned)`touch pwned`"\'* \\n', 0o600, 0o700, '$(touch pwned)`touch pwned`"\'* \\n', None),
    (None, None, 0o700, None, 'unreadable'),
    ('', 0o600, 0o700, None, None),
    (' \r\n\t\n', 0o600, 0o700, None, None),
    (FAKE_KEY, 0o000, 0o700, None, 'unreadable'),
    (FAKE_KEY, 0o644, 0o700, None, 'file_mode'),
    (FAKE_KEY, 0o600, 0o755, None, 'directory_mode'),
    ('symlink', None, 0o700, None, 'unreadable'),
    (b'\xff\xfe' + FAKE_KEY.encode(), 0o600, 0o700, None, 'not_utf8'),
], ids=['plain', 'newline', 'whitespace', 'shell-metacharacters', 'missing', 'empty', 'blank', 'unreadable',
        'shared-file', 'shared-dir', 'symlink', 'not-utf8'])
def test_refresh_brief_key_file(tmp_path, content, mode, dir_mode, expected, rejected):
    """真跑 refresh.sh 与真 rebang.brief（合成输入、假 HTTP 出口）；HOME 是临时目录，绝不读真实 key。"""
    path = '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin'
    if not shutil.which('flock', path=path):
        pytest.skip('flock not installed')
    if mode == 0 and os.geteuid() == 0:
        pytest.skip('root can read any file')
    tmp_path = tmp_path.resolve()
    checkout, home = tmp_path / 'checkout', tmp_path / 'home'
    (checkout / 'tools').mkdir(parents=True)
    shutil.copy2(ROOT / 'tools/rebang_refresh.sh', checkout / 'tools/rebang_refresh.sh')
    (checkout / 'rebang').symlink_to(ROOT / 'rebang')
    (home / '.config/rebang').mkdir(parents=True)
    key_file = home / '.config/rebang/deepseek-api-key'
    if content == 'symlink':
        (tmp_path / 'elsewhere').write_text(FAKE_KEY)
        (tmp_path / 'elsewhere').chmod(0o600)
        key_file.symlink_to(tmp_path / 'elsewhere')
    elif content is not None:
        key_file.write_bytes(content if isinstance(content, bytes) else content.encode())
        key_file.chmod(mode)
    key_file.parent.chmod(dir_mode)
    _write_synthetic_inputs(checkout / 'var/rebang/in')
    (checkout / 'tools/brief_driver.py').write_text(BRIEF_DRIVER, encoding='utf-8')
    # 每一步记下自己环境里的 key；只有读 key 的 -c 和 rebang.brief 真跑。
    fake_py = checkout / 'tools/fake-py'
    fake_py.write_text(f'''#!/bin/sh
real={shlex.quote(sys.executable)}
case "$1" in -c) exec "$real" "$@" ;; esac
printf '%s' "${{REBANG_TRANSLATE_API_KEY-unset}}" > "seen-$2"
printf '%s\\n' "$*" >> args
case "$2" in
    rebang.brief) shift 2; exec "$real" tools/brief_driver.py {shlex.quote(str(ROOT / 'tests'))} "$@" ;;
    rebang.ingest) cp var/rebang/in/ingest.json var/rebang/in/ingest.json.tmp ;;
    rebang.site) mkdir -p "$6/data"; printf ok > "$6/index.html"; printf '{{}}' > "$6/data/meta.json" ;;
esac
''', encoding='utf-8')
    fake_py.chmod(0o755)

    result = subprocess.run(['sh', 'tools/rebang_refresh.sh', '--no-publish'], cwd=checkout,
                            env={'PATH': path, 'HOME': str(home), 'BOX_PYTHON': str(fake_py)},
                            capture_output=True, text=True)

    assert result.returncode == 0, result.stdout + result.stderr
    assert 'ok   brief' in result.stdout and 'ok   build' in result.stdout
    assert (checkout / 'seen-rebang.brief').read_text() == (expected or '')
    for step in ('rebang.tgmeta', 'rebang.bloggers', 'rebang.ingest', 'rebang.site'):
        assert (checkout / f'seen-{step}').read_text() == 'unset'
    record = json.loads((checkout / 'var/rebang/logs/brief.jsonl').read_text(encoding='utf-8'))
    today = NOW.date().isoformat()
    archived = checkout / f'var/rebang/brief-archive/{today}.json'
    claimed = checkout / f'var/rebang/brief-state/{today}.state.json'
    if expected:
        assert (record['status'], record['reason']) == ('ok', None)
        assert (checkout / 'authorization').read_text() == f'Bearer {expected}'
        assert archived.is_file() and claimed.is_file()
    else:
        assert (record['status'], record['reason']) == ('degraded', 'api_key_missing')
        assert not (checkout / 'authorization').exists()
        assert not archived.exists() and not claimed.exists()  # 不占当日名额，补好 key 后下一轮还能生成
    assert not (checkout / 'pwned').exists()
    logs = ''.join(p.read_text(encoding='utf-8') for p in (checkout / 'var/rebang/logs').iterdir())
    if rejected:
        assert f'brief key file rejected: {rejected}\n' in logs
    else:
        assert 'rejected' not in logs
    public = logs + result.stdout + result.stderr + (checkout / 'args').read_text()
    assert FAKE_KEY not in public and 'pwned' not in public


FAKE_GW_TOKEN = 'synthetic-gateway-token-for-brief-tests'
BRIEF_GATEWAY_DRIVER = '''
import io, json, sys
from pathlib import Path
sys.path[:0] = [str(Path.cwd()), sys.argv.pop(1)]
from test_rebang_brief import NOW, _valid_mock_reply
from rebang import ai_gateway
from rebang.brief import __main__ as cli, generate

def fake_open(provider):
    def _open(request, timeout):
        Path('route').write_text(json.dumps({
            'provider': provider,
            'url': request.full_url,
            'authorization': request.get_header('Authorization'),
            'model': json.loads(request.data)['model'],
        }), encoding='utf-8')
        payload = json.loads(json.loads(request.data)['messages'][1]['content'])
        content = json.dumps(_valid_mock_reply(payload))
        return io.BytesIO(json.dumps({'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]}).encode())
    return _open

generate.OPENER.open = fake_open('deepseek')
ai_gateway.GATEWAY_HTTPS_OPENER.open = fake_open('gateway')
sys.exit(cli.main([*sys.argv[1:], '--now', NOW.isoformat()]))
'''


@pytest.mark.parametrize('gw_content, gw_mode, expect_gateway, rejected', [
    (
        '# comment\n'
        'REBANG_AI_GATEWAY_URL=https://ai-gw.kwinweng.com\n'
        f'REBANG_AI_GATEWAY_TOKEN={FAKE_GW_TOKEN}\n'
        'REBANG_AI_GATEWAY_TRANSLATE_MODEL=3.8-flash\n'
        'REBANG_AI_GATEWAY_BRIEF_MODEL=3.8-flash\n'
        'UNRELATED_SECRET=ignored\n',
        0o600,
        True,
        None,
    ),
    (
        'REBANG_AI_GATEWAY_URL=https://ai-gw.kwinweng.com\n'
        'REBANG_AI_GATEWAY_TOKEN=$(touch pwned)`touch pwned`"\'* \\n\n'
        'REBANG_AI_GATEWAY_BRIEF_MODEL=3.8-flash\n',
        0o600,
        True,
        None,
    ),
    (None, None, False, None),
    (
        f'REBANG_AI_GATEWAY_URL=https://ai-gw.kwinweng.com\nREBANG_AI_GATEWAY_TOKEN={FAKE_GW_TOKEN}\n',
        0o644,
        False,
        'file_mode',
    ),
    ('symlink', None, False, 'unreadable'),
    (b'\xff\xfeREBANG_AI_GATEWAY_TOKEN=bad\n', 0o600, False, 'not_utf8'),
], ids=['valid-0600', 'shell-metacharacters', 'missing-uses-deepseek', 'shared-0644-rejected', 'symlink-rejected', 'not-utf8-rejected'])
def test_refresh_brief_gateway_env_file(tmp_path, gw_content, gw_mode, expect_gateway, rejected):
    """rebang_refresh.sh 安全可选加载 ~/.config/rebang/ai-gateway.env（只进简报进程、零回显、缺/非法文件保留 DeepSeek）。"""
    path = '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin'
    if not shutil.which('flock', path=path):
        pytest.skip('flock not installed')
    tmp_path = tmp_path.resolve()
    checkout, home = tmp_path / 'checkout', tmp_path / 'home'
    (checkout / 'tools').mkdir(parents=True)
    shutil.copy2(ROOT / 'tools/rebang_refresh.sh', checkout / 'tools/rebang_refresh.sh')
    (checkout / 'rebang').symlink_to(ROOT / 'rebang')
    cfg_dir = home / '.config/rebang'
    cfg_dir.mkdir(parents=True)
    key_file = cfg_dir / 'deepseek-api-key'
    key_file.write_text(FAKE_KEY + '\n', encoding='utf-8')
    key_file.chmod(0o600)
    gw_file = cfg_dir / 'ai-gateway.env'
    if gw_content == 'symlink':
        elsewhere = tmp_path / 'gw-elsewhere.env'
        elsewhere.write_text(
            f'REBANG_AI_GATEWAY_URL=https://ai-gw.kwinweng.com\nREBANG_AI_GATEWAY_TOKEN={FAKE_GW_TOKEN}\n',
            encoding='utf-8',
        )
        elsewhere.chmod(0o600)
        gw_file.symlink_to(elsewhere)
    elif gw_content is not None:
        gw_file.write_bytes(gw_content if isinstance(gw_content, bytes) else gw_content.encode('utf-8'))
        gw_file.chmod(gw_mode)
    cfg_dir.chmod(0o700)

    _write_synthetic_inputs(checkout / 'var/rebang/in')
    (checkout / 'tools/brief_gw_driver.py').write_text(BRIEF_GATEWAY_DRIVER, encoding='utf-8')
    fake_py = checkout / 'tools/fake-py'
    fake_py.write_text(f'''#!/bin/sh
real={shlex.quote(sys.executable)}
case "$1" in -c) exec "$real" "$@" ;; esac
printf '%s|%s|%s|%s' "${{REBANG_AI_GATEWAY_URL-unset}}" "${{REBANG_AI_GATEWAY_TOKEN-unset}}" "${{REBANG_AI_GATEWAY_BRIEF_MODEL-unset}}" "${{UNRELATED_SECRET-unset}}" > "seen-gw-$2"
printf '%s\\n' "$*" >> args
case "$2" in
    rebang.brief) shift 2; exec "$real" tools/brief_gw_driver.py {shlex.quote(str(ROOT / 'tests'))} "$@" ;;
    rebang.ingest) cp var/rebang/in/ingest.json var/rebang/in/ingest.json.tmp ;;
    rebang.site) mkdir -p "$6/data"; printf ok > "$6/index.html"; printf '{{}}' > "$6/data/meta.json" ;;
esac
''', encoding='utf-8')
    fake_py.chmod(0o755)

    result = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish'],
        cwd=checkout,
        env={'PATH': path, 'HOME': str(home), 'BOX_PYTHON': str(fake_py)},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert 'ok   brief' in result.stdout and 'ok   build' in result.stdout
    for step in ('rebang.tgmeta', 'rebang.bloggers', 'rebang.ingest', 'rebang.site'):
        assert (checkout / f'seen-gw-{step}').read_text(encoding='utf-8') == 'unset|unset|unset|unset'
    assert not (checkout / 'pwned').exists()

    route = json.loads((checkout / 'route').read_text(encoding='utf-8'))
    record = json.loads((checkout / 'var/rebang/logs/brief.jsonl').read_text(encoding='utf-8'))
    assert (record['status'], record['reason']) == ('ok', None)
    if expect_gateway:
        assert route['provider'] == 'gateway'
        assert route['url'] == 'https://ai-gw.kwinweng.com/v1/chat/completions'
        assert route['model'] == '3.8-flash'
        assert record['provider'] == 'ai-gateway'
        assert (checkout / 'seen-gw-rebang.brief').read_text(encoding='utf-8').endswith('|unset')
        if 'pwned' in str(gw_content):
            assert route['authorization'] == 'Bearer $(touch pwned)`touch pwned`"\'* \\n'
        else:
            assert route['authorization'] == f'Bearer {FAKE_GW_TOKEN}'
    else:
        assert route['provider'] == 'deepseek'
        assert route['model'] == 'deepseek-flash'
        assert route['authorization'] == f'Bearer {FAKE_KEY}'

    logs = ''.join(p.read_text(encoding='utf-8') for p in (checkout / 'var/rebang/logs').iterdir())
    if rejected:
        assert f'brief gateway env file rejected: {rejected}\n' in logs
    else:
        assert 'brief gateway env file rejected' not in logs
    public = logs + result.stdout + result.stderr + (checkout / 'args').read_text(encoding='utf-8')
    assert FAKE_KEY not in public and FAKE_GW_TOKEN not in public and 'pwned' not in public


def _write_overflow_synthetic_inputs(
    in_dir: Path,
    *,
    n_bloggers: int = 12,
    n_channels: int = 6,
    base_now: datetime = NOW,
):
    """构造足够大的纯合成候选池（默认 12 博主 + 6 频道），用于尾序截断与边界红队测试。"""
    in_dir.mkdir(parents=True, exist_ok=True)
    platforms = ['blog', 'youtube', 'x', 'wechat', 'weibo', 'jike']
    posts = [
        _blogger_post(
            i,
            hours_ago=i,
            platform=platforms[(i - 1) % len(platforms)],
            extra={
                'published_at': (base_now - timedelta(hours=i)).isoformat(),
                'fetched_at': base_now.isoformat(),
            },
        )
        for i in range(1, n_bloggers + 1)
    ]
    channel_specs = [
        ('tech-ai', 'mit-news-ai', '合成科技联播', '芯片制造工艺实现新突破'),
        ('finance', 'chattymoney', '合成财经速览', '全球债券市场收益率明显回落'),
        ('current', 'cna-world', '合成国际观察', '多边气候协议推进碳核算细则'),
        ('tools', 'selfhst', '合成开源周报', '轻量级容器编排工具发布新版'),
        ('tech-ai', 'mit-news-ai', '合成科技联播', '开源编译器大幅降低内存开销'),
        ('finance', 'chattymoney', '合成财经速览', '跨境支付结算系统升级延迟减半'),
    ]
    news = [
        _channel_news(
            i,
            channel=channel_specs[(i - 1) % len(channel_specs)][0],
            source_id=channel_specs[(i - 1) % len(channel_specs)][1],
            source_name=channel_specs[(i - 1) % len(channel_specs)][2],
            hours_ago=i,
            title=f'合成频道第 {i} 条：{channel_specs[(i - 1) % len(channel_specs)][3]}',
            summary=f'第 {i} 条合成频道重点中文摘要，聚焦{channel_specs[(i - 1) % len(channel_specs)][3]}。',
            extra={
                'published_at': (base_now - timedelta(hours=i)).isoformat(),
                'fetched_at': base_now.isoformat(),
            },
        )
        for i in range(1, n_channels + 1)
    ]
    (in_dir / 'bloggers.json').write_text(
        json.dumps(_envelope(posts, 'bloggers', generated_at=base_now.isoformat()), ensure_ascii=False),
        encoding='utf-8',
    )
    (in_dir / 'ingest.json').write_text(
        json.dumps(_envelope(news, 'ingest', generated_at=base_now.isoformat()), ensure_ascii=False),
        encoding='utf-8',
    )
    return posts, news


def _make_reply_with_counts(payload, group_sizes: list[int], n_channels: int):
    bloggers = payload['bloggers']
    channels = payload['channels']
    assert len(bloggers) >= sum(group_sizes), f'need {sum(group_sizes)} bloggers, got {len(bloggers)}'
    assert len(channels) >= n_channels, f'need {n_channels} channels, got {len(channels)}'
    group_meta = [
        ('ai-eng', 'AI 与工程实践'),
        ('product-life', '产品与数字生活'),
        ('dev-tools', '开发工具与效率'),
        ('industry', '行业观察与思考'),
    ]
    groups = []
    cursor = 0
    for idx, size in enumerate(group_sizes):
        gid, gname = group_meta[idx % len(group_meta)]
        chunk = bloggers[cursor : cursor + size]
        cursor += size
        groups.append({
            'id': gid if idx < len(group_meta) else f'{gid}-{idx + 1}',
            'name': gname,
            'items': [
                {
                    'item_id': c['item_id'],
                    'title_zh': f"精炼标题：{c['title'][:24]}",
                    'summary_zh': f"围绕 {c['author']} 的最新实践，总结了可复用的工程步骤与避坑经验。",
                }
                for c in chunk
            ],
        })
    return {
        'short_lead': '今日订阅博主聚焦端侧推理降本与工程自动化实践，另附重点频道大事件补位。',
        'overview': (
            '今天你订阅的工程博主集中讨论了端侧小模型落地与单机自动化维护的实操经验。'
            '产品与内容创作者则分享了静态化交付与低打扰个人工具的设计取舍。'
            '重点频道补位涵盖科技基础设施与宏观财经大事件，两分钟即可通览全局。'
        ),
        'groups': groups,
        'channels': [
            {
                'item_id': c['item_id'],
                'title_zh': f"频道重点：{c['title'][:24]}",
                'summary_zh': f"来自 {c['source_name']} 的重点动态，交代了关键进展与后续观察点。",
            }
            for c in channels[:n_channels]
        ],
    }


@pytest.mark.parametrize(
    'day, group_sizes, expected_group_sizes, expected_trim_count',
    [
        ('2026-12-14', [4, 4, 3], [4, 4, 1], 2),  # 复现 12-14：11 条博主跨 3 组 -> 截断至 9 条
        ('2026-12-15', [4, 3, 3], [4, 3, 2], 1),  # 复现 12-15：10 条博主跨 3 组 -> 截断至 9 条
    ],
    ids=['repro-12-14-11-bloggers', 'repro-12-15-10-bloggers'],
)
def test_overflow_bloggers_tail_trimmed_deterministically(tmp_path, day, group_sizes, expected_group_sizes, expected_trim_count):
    in_dir = tmp_path / 'in'
    _write_overflow_synthetic_inputs(in_dir, n_bloggers=12, n_channels=5)
    bloggers, channels, _ = select_candidates(in_dir, now=NOW)
    payload = brief_gen._build_user_payload(day, bloggers, channels)
    reply = _make_reply_with_counts(payload, group_sizes, n_channels=3)
    expected_kept = [b['item_id'] for b in payload['bloggers'][:9]]
    expected_dropped = [b['item_id'] for b in payload['bloggers'][9 : 9 + expected_trim_count]]

    dropped: list[str] = []
    doc = validate_model_output(
        reply,
        bloggers,
        channels,
        date_str=day,
        generated_at=f'{day}T06:14:00+08:00',
        dropped=dropped,
    )
    assert [len(g['items']) for g in doc['groups']] == expected_group_sizes
    assert all(g['items'] for g in doc['groups'])
    assert [it['item_id'] for g in doc['groups'] for it in g['items']] == expected_kept
    assert dropped == expected_dropped
    assert len(doc['channels']) == 3
    # 截断产物须通过文档级二次校验
    assert validate_brief_document(doc, expected_date=day) == doc


@pytest.mark.parametrize('n_channels', [4, 5], ids=['4-channels', '5-channels'])
def test_overflow_channels_tail_trimmed_and_combined_with_bloggers(tmp_path, n_channels):
    in_dir = tmp_path / 'in'
    _write_overflow_synthetic_inputs(in_dir, n_bloggers=12, n_channels=6)
    bloggers, channels, _ = select_candidates(in_dir, now=NOW)
    payload = brief_gen._build_user_payload('2026-12-15', bloggers, channels)

    # 仅频道超限（4 / 5 条）-> 尾序截断至 3 条并记录 dropped
    reply = _make_reply_with_counts(payload, [4, 4], n_channels=n_channels)
    dropped: list[str] = []
    doc = validate_model_output(
        reply, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00', dropped=dropped,
    )
    assert [c['item_id'] for c in doc['channels']] == [c['item_id'] for c in payload['channels'][:3]]
    assert dropped == [c['item_id'] for c in payload['channels'][3:n_channels]]

    # 博主 11 条 + 频道 5 条同时超限 -> 分别截断至 9 与 3，总计 12 条
    both_over = _make_reply_with_counts(payload, [4, 4, 3], n_channels=5)
    both_dropped: list[str] = []
    both_doc = validate_model_output(
        both_over, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00', dropped=both_dropped,
    )
    assert sum(len(g['items']) for g in both_doc['groups']) == 9
    assert len(both_doc['channels']) == 3
    assert both_dropped == (
        [b['item_id'] for b in payload['bloggers'][9:11]]
        + [c['item_id'] for c in payload['channels'][3:5]]
    )


def test_tail_trim_removes_emptied_trailing_groups_including_single_remaining_group(tmp_path):
    in_dir = tmp_path / 'in'
    _write_overflow_synthetic_inputs(in_dir, n_bloggers=12, n_channels=5)
    bloggers, channels, _ = select_candidates(in_dir, now=NOW)
    payload = brief_gen._build_user_payload('2026-12-15', bloggers, channels)

    # a. 4 组 (3+3+3+2=11)：第 4 组整组清空并被干净移除
    reply_four = _make_reply_with_counts(payload, [3, 3, 3, 2], n_channels=3)
    dropped_four: list[str] = []
    doc_four = validate_model_output(
        reply_four, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00', dropped=dropped_four,
    )
    assert [g['id'] for g in doc_four['groups']] == ['ai-eng', 'product-life', 'dev-tools']
    assert [len(g['items']) for g in doc_four['groups']] == [3, 3, 3]
    assert dropped_four == [b['item_id'] for b in payload['bloggers'][9:11]]

    # b. 首组独揽 9 条 + 组 2 塞 2 条：尾序截断后仅剩 1 组（9 条），符合 validate_brief_document 契约
    reply_single = _make_reply_with_counts(payload, [9, 2], n_channels=2)
    dropped_single: list[str] = []
    doc_single = validate_model_output(
        reply_single, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00', dropped=dropped_single,
    )
    assert len(doc_single['groups']) == 1
    assert doc_single['groups'][0]['id'] == 'ai-eng'
    assert len(doc_single['groups'][0]['items']) == 9
    assert dropped_single == [b['item_id'] for b in payload['bloggers'][9:11]]
    assert validate_brief_document(doc_single, expected_date='2026-12-15') == doc_single

    # c. 首组 10 条 + 组 2 塞 2 条：首组截 1 条、组 2 整组移除，dropped 按原顺序记满 3 条
    reply_ten_two = _make_reply_with_counts(payload, [10, 2], n_channels=2)
    dropped_ten_two: list[str] = []
    doc_ten_two = validate_model_output(
        reply_ten_two, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00', dropped=dropped_ten_two,
    )
    assert len(doc_ten_two['groups']) == 1
    assert len(doc_ten_two['groups'][0]['items']) == 9
    assert dropped_ten_two == [b['item_id'] for b in payload['bloggers'][9:12]]


def test_below_minimum_quota_still_rejected_strictly(tmp_path):
    in_dir = tmp_path / 'in'
    _write_overflow_synthetic_inputs(in_dir, n_bloggers=12, n_channels=5)
    bloggers, channels, _ = select_candidates(in_dir, now=NOW)
    payload = brief_gen._build_user_payload('2026-12-15', bloggers, channels)

    # 候选充足时仅 5 条博主 (<6) -> 仍严格抛 BriefValidationError
    too_few_bloggers = _make_reply_with_counts(payload, [3, 2], n_channels=3)
    with pytest.raises(BriefValidationError, match=r'blogger count 5 outside \[6, 9\]'):
        validate_model_output(
            too_few_bloggers, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00',
        )

    # 候选充足时仅 1 条频道 (<2) -> 仍严格抛 BriefValidationError（即便博主超 9 条被截断）
    too_few_channels = _make_reply_with_counts(payload, [4, 4, 3], n_channels=1)
    with pytest.raises(BriefValidationError, match=r'channel count 1 outside \[2, 3\]'):
        validate_model_output(
            too_few_channels, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00',
        )


def test_overflow_items_still_validated_before_trim_fail_closed(tmp_path):
    """先严校验、后尾序截断：位于第 10/11 位或第 4/5 位的非法项绝不能靠截断逃过拒绝逻辑。"""
    in_dir = tmp_path / 'in'
    _write_overflow_synthetic_inputs(in_dir, n_bloggers=12, n_channels=5)
    bloggers, channels, _ = select_candidates(in_dir, now=NOW)
    payload = brief_gen._build_user_payload('2026-12-15', bloggers, channels)

    # 1. 第 10 位博主是幻觉 ID -> 整份拒绝
    bad_id = _make_reply_with_counts(payload, [4, 4, 3], n_channels=3)
    bad_id['groups'][2]['items'][1]['item_id'] = 'ghost-blogger:99999'
    with pytest.raises(BriefValidationError, match='unknown or non-blogger item_id'):
        validate_model_output(bad_id, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00')

    # 2. 第 11 位博主摘要泄露未译英文 -> 整份拒绝
    bad_en_summary = _make_reply_with_counts(payload, [4, 4, 3], n_channels=3)
    bad_en_summary['groups'][2]['items'][2]['summary_zh'] = 'Untranslated English sentence hiding in the eleventh blogger slot.'
    with pytest.raises(BriefValidationError, match='blogger summary_zh failed chinese gate'):
        validate_model_output(bad_en_summary, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00')

    # 3. 第 10 位博主标题泄露未译英文 -> 整份拒绝
    bad_en_title = _make_reply_with_counts(payload, [4, 4, 3], n_channels=3)
    bad_en_title['groups'][2]['items'][1]['title_zh'] = 'Pure English headline trying to bypass the chinese gate'
    with pytest.raises(BriefValidationError, match='blogger title_zh failed chinese gate'):
        validate_model_output(bad_en_title, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00')

    # 4. 第 11 位博主与第 1 位重复 ID -> 整份拒绝
    dup_tail = _make_reply_with_counts(payload, [4, 4, 3], n_channels=3)
    dup_tail['groups'][2]['items'][2]['item_id'] = dup_tail['groups'][0]['items'][0]['item_id']
    with pytest.raises(BriefValidationError, match='duplicate item_id'):
        validate_model_output(dup_tail, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00')

    # 5. 第 10/11 位所在尾部新组名未过中文闸门 -> 整份拒绝（即便整组会被截掉）
    bad_group_name = _make_reply_with_counts(payload, [5, 4, 2], n_channels=3)
    bad_group_name['groups'][2]['name'] = 'Untranslated English Topic Name'
    with pytest.raises(BriefValidationError, match='group\\[3\\] name failed chinese gate'):
        validate_model_output(bad_group_name, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00')

    # 6. 第 4 位频道未过中文闸门 -> 整份拒绝
    bad_ch_tail = _make_reply_with_counts(payload, [4, 4], n_channels=4)
    bad_ch_tail['channels'][3]['summary_zh'] = 'Untranslated English channel summary in fourth slot.'
    with pytest.raises(BriefValidationError, match='channel summary_zh failed chinese gate'):
        validate_model_output(bad_ch_tail, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00')

    # 7. 错位条目 + 超限组合：第 2 条为真实频道 ID（先丢弃），剩 10 条合法博主（再尾序截掉第 10 条）
    mixed = _make_reply_with_counts(payload, [5, 5], n_channels=3)
    misplaced_ch_id = payload['channels'][4]['item_id']
    mixed['groups'][0]['items'].insert(1, {
        'item_id': misplaced_ch_id,
        'title_zh': '错位频道条目',
        'summary_zh': '真实频道条目被误放进博主分组。',
    })
    dropped: list[str] = []
    doc = validate_model_output(
        mixed, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00', dropped=dropped,
    )
    assert sum(len(g['items']) for g in doc['groups']) == 9
    assert all(it['source_type'] == 'blogger' for g in doc['groups'] for it in g['items'])
    assert dropped == [misplaced_ch_id, payload['bloggers'][9]['item_id']]


@pytest.mark.parametrize(
    'group_sizes, n_channels',
    [([3, 3], 2), ([4, 4], 3), ([5, 4], 2), ([3, 3, 3], 3)],
    ids=['6b-2c', '8b-3c', '9b-2c', '9b-3c'],
)
def test_normal_range_unchanged_and_dropped_empty(tmp_path, group_sizes, n_channels):
    in_dir = tmp_path / 'in'
    _write_overflow_synthetic_inputs(in_dir, n_bloggers=12, n_channels=5)
    bloggers, channels, _ = select_candidates(in_dir, now=NOW)
    payload = brief_gen._build_user_payload('2026-12-15', bloggers, channels)
    reply = _make_reply_with_counts(payload, group_sizes, n_channels=n_channels)
    dropped: list[str] = []
    doc = validate_model_output(
        reply, bloggers, channels, date_str='2026-12-15', generated_at='2026-12-15T06:14:00+08:00', dropped=dropped,
    )
    assert dropped == []
    assert [len(g['items']) for g in doc['groups']] == group_sizes
    assert len(doc['channels']) == n_channels
    assert [it['item_id'] for g in doc['groups'] for it in g['items']] == [
        b['item_id'] for b in payload['bloggers'][: sum(group_sizes)]
    ]
    assert [c['item_id'] for c in doc['channels']] == [c['item_id'] for c in payload['channels'][:n_channels]]


def test_overflow_trim_preserves_daily_once_state_lock_and_zero_retries(tmp_path):
    in_dir = tmp_path / 'in'
    day_now = datetime(2026, 12, 15, 6, 14, tzinfo=BEIJING)
    _write_overflow_synthetic_inputs(in_dir, n_bloggers=12, n_channels=5, base_now=day_now)

    # 场景 1：超限合法输出 -> 单次调用即截断落盘完成，当日后续请求走缓存、0 重试
    archive_ok = tmp_path / 'archive-ok'
    state_ok = tmp_path / 'state-ok'
    log_ok = tmp_path / 'logs' / 'ok.jsonl'
    ok_calls = 0

    def overflow_ok_caller(payload, timeout):
        nonlocal ok_calls
        ok_calls += 1
        return _make_reply_with_counts(payload, [4, 4, 3], n_channels=4), {'prompt_tokens': 1100, 'completion_tokens': 700}

    res_ok = generate_brief(
        in_dir=in_dir,
        archive_dir=archive_ok,
        state_dir=state_ok,
        log_path=log_ok,
        now=day_now,
        caller=overflow_ok_caller,
    )
    assert res_ok['status'] == 'ok', res_ok
    assert res_ok['blogger_count'] == 9
    assert res_ok['channel_count'] == 3
    assert len(res_ok['dropped_misplaced']) == 3  # 2 条超限博主 + 1 条超限频道
    assert ok_calls == 1
    state_data = json.loads((state_ok / '2026-12-15.state.json').read_text(encoding='utf-8'))
    assert state_data['status'] == 'completed'
    assert state_data['blogger_count'] == 9
    assert state_data['channel_count'] == 3

    again_ok = generate_brief(
        in_dir=in_dir,
        archive_dir=archive_ok,
        state_dir=state_ok,
        log_path=log_ok,
        now=datetime(2026, 12, 15, 7, 5, tzinfo=BEIJING),
        caller=overflow_ok_caller,
    )
    assert again_ok['status'] == 'cached'
    assert ok_calls == 1

    # 场景 2：超限但尾部含非法英文 -> 单次调用后降级并锁定当日 already_attempted，0 自动重试
    archive_bad = tmp_path / 'archive-bad'
    state_bad = tmp_path / 'state-bad'
    log_bad = tmp_path / 'logs' / 'bad.jsonl'
    bad_calls = 0

    def overflow_bad_caller(payload, timeout):
        nonlocal bad_calls
        bad_calls += 1
        reply = _make_reply_with_counts(payload, [4, 4, 3], n_channels=3)
        reply['groups'][2]['items'][2]['summary_zh'] = 'Untranslated English summary in tail item must still fail.'
        return reply, {'prompt_tokens': 1100, 'completion_tokens': 650}

    res_bad = generate_brief(
        in_dir=in_dir,
        archive_dir=archive_bad,
        state_dir=state_bad,
        log_path=log_bad,
        now=day_now,
        caller=overflow_bad_caller,
    )
    assert res_bad['status'] == 'degraded'
    assert 'failed chinese gate' in res_bad['reason']
    assert bad_calls == 1
    assert not (archive_bad / '2026-12-15.json').exists()
    bad_state = json.loads((state_bad / '2026-12-15.state.json').read_text(encoding='utf-8'))
    assert bad_state['status'] == 'failed'

    retry_blocked = generate_brief(
        in_dir=in_dir,
        archive_dir=archive_bad,
        state_dir=state_bad,
        log_path=log_bad,
        now=datetime(2026, 12, 15, 7, 5, tzinfo=BEIJING),
        caller=overflow_bad_caller,
    )
    assert retry_blocked['status'] == 'skipped'
    assert retry_blocked['reason'] == 'already_attempted'
    assert bad_calls == 1


def test_app_css_brief_section_adds_zero_new_css_variables():
    css = (ROOT / 'web-v11/app.css').read_text(encoding='utf-8')
    marker = '每日简报（#/brief'
    assert marker in css
    brief_css = css.split(marker, 1)[1]
    assert not re.search(r'--[a-zA-Z0-9_-]+\s*:', brief_css), '每日简报样式禁止新增 CSS 变量'


# ---------- item:692 PR-C 均衡采样与 Prompt 增量规则红队回归测试 ----------


def test_prc_round_robin_bloggers_high_freq_x_and_low_freq_platforms_all_enter(tmp_path):
    """红队①：62 个高频 X 号（最新）与低产公众号/即刻/微博/博客/YouTube/电报同窗，全平台必入池且前排轮询分散。"""
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    posts = []
    # 62 个 X 账号各发 3 条极新帖（共 186 条，1-3 小时内）
    for acc_idx in range(1, 63):
        for seq in range(1, 4):
            post_id = acc_idx * 10 + seq
            posts.append(_blogger_post(
                post_id,
                hours_ago=0.5 + (acc_idx * 0.02) + (seq * 0.005),
                platform='x',
                author=f'X高频博主{acc_idx}',
                extra={
                    'id': f'x-hf_{acc_idx}:{seq}',
                    'source_id': f'x-hf_{acc_idx}',
                    'blogger': {'platform': 'x', 'handle': f'hf_{acc_idx}', 'display_name': f'X高频博主{acc_idx}'},
                },
            ))
    # 其余 6 个低产平台各发 2-3 条较早帖（15-24 小时前）
    low_specs = [
        ('blog', 3),
        ('wechat', 2),
        ('jike', 2),
        ('weibo', 3),
        ('youtube', 2),
        ('telegram', 2),
    ]
    seq_no = 5000
    for plat, count in low_specs:
        for idx in range(1, count + 1):
            seq_no += 1
            posts.append(_blogger_post(
                seq_no,
                hours_ago=15 + idx,
                platform=plat,
                author=f'{plat}低产博主{idx}',
                extra={
                    'id': f'{plat}-lf_{idx}:{seq_no}',
                    'source_id': f'{plat}-lf_{idx}',
                    'blogger': {'platform': plat, 'handle': f'lf_{idx}', 'display_name': f'{plat}低产博主{idx}'},
                },
            ))

    (in_dir / 'bloggers.json').write_text(json.dumps(_envelope(posts, 'bloggers'), ensure_ascii=False), encoding='utf-8')
    (in_dir / 'ingest.json').write_text(json.dumps(_envelope([], 'ingest'), ensure_ascii=False), encoding='utf-8')

    bloggers, channels, stats = select_candidates(in_dir, now=NOW)
    assert channels == []
    assert len(bloggers) == brief_gen.MAX_BLOGGER_CANDIDATES == 40

    # 所有 7 个有稿平台全部入池，低产平台不被高频 X 淹没
    plat_counts = stats['blogger_platform_counts']
    assert set(plat_counts) == {'blog', 'wechat', 'jike', 'weibo', 'youtube', 'telegram', 'x'}
    assert plat_counts['blog'] == 3
    assert plat_counts['wechat'] == 2
    assert plat_counts['jike'] == 2
    assert plat_counts['weibo'] == 3
    assert plat_counts['youtube'] == 2
    assert plat_counts['telegram'] == 2

    # 单账号（platform_id:author）严格 <= 2
    author_counts: dict[str, int] = {}
    for rec in bloggers:
        key = f"{rec['platform_id']}:{rec['author']}"
        author_counts[key] = author_counts.get(key, 0) + 1
    assert max(author_counts.values()) <= 2

    # 输出严格保持轮询序，前 7 条覆盖全部 7 个平台，不按时间重排回 X 霸占前排
    assert [r['platform_id'] for r in bloggers[:7]] == list(brief_gen.BLOGGER_BUCKET_ORDER)
    assert [r['platform_id'] for r in bloggers[:14]].count('x') == 2


def test_prc_channels_single_source_cap_and_round3_floor_stops_at_six(tmp_path):
    """红队②：高频单源频道封顶 <=2；低产场景第 3 轮仅保底补到 6 条即止，绝不硬凑 25 条。"""
    # 场景 A：5 频道齐全 + digital 单源高频（20 条）-> 全频道轮询入池，单源严格 <= 2
    in_full = tmp_path / 'in-full'
    in_full.mkdir()
    news_full = []
    for i in range(1, 21):
        news_full.append(_channel_news(
            i,
            channel='digital',
            source_id='android-authority',
            source_name='Android Authority',
            hours_ago=0.5 + i * 0.1,
            title=f'数码高频源第 {i} 条：移动端系统底层优化细节',
            summary=f'第 {i} 条数码高频源完整中文新闻摘要，说明系统底层性能优化与测试数据。',
        ))
    other_channels = [
        ('tech-ai', 'mit-news-ai', '合成科技甲', 3),
        ('tech-ai', 'github-blog', '合成科技乙', 3),
        ('finance', 'chattymoney', '合成财经甲', 3),
        ('tools', 'selfhst', '合成工具甲', 3),
        ('current', 'cna-world', '合成时事甲', 3),
    ]
    idx = 100
    for slug, sid, sname, cnt in other_channels:
        for j in range(cnt):
            idx += 1
            news_full.append(_channel_news(
                idx,
                channel=slug,
                source_id=sid,
                source_name=sname,
                hours_ago=6 + j,
            ))
    (in_full / 'ingest.json').write_text(json.dumps(_envelope(news_full, 'ingest'), ensure_ascii=False), encoding='utf-8')
    _, picked_full, stats_full = select_candidates(in_full, now=NOW)
    assert [c['channel_slug'] for c in picked_full[:5]] == list(brief_gen.CHANNEL_BUCKET_ORDER)
    source_counts: dict[str, int] = {}
    for c in picked_full:
        source_counts[c['source_id']] = source_counts.get(c['source_id'], 0) + 1
    assert source_counts['android-authority'] == 2
    assert max(source_counts.values()) <= 2
    assert stats_full['channel_slug_counts']['digital'] == 2

    # 场景 B：低产场景（仅 1 条 tech-ai + 20 条 android-authority）-> 第 3 轮只补到 6 条即止，绝不凑满 25
    in_sparse = tmp_path / 'in-sparse'
    in_sparse.mkdir()
    news_sparse = [
        _channel_news(1, channel='tech-ai', source_id='mit-news-ai', source_name='合成科技甲', hours_ago=5),
        *[
            _channel_news(
                10 + i,
                channel='digital',
                source_id='android-authority',
                source_name='Android Authority',
                hours_ago=1 + i * 0.2,
                title=f'高频数码单源第 {i} 条：终端芯片评测更新',
                summary=f'第 {i} 条高频数码单源完整中文新闻摘要，介绍评测细节与续航对比。',
            )
            for i in range(1, 21)
        ],
    ]
    (in_sparse / 'ingest.json').write_text(json.dumps(_envelope(news_sparse, 'ingest'), ensure_ascii=False), encoding='utf-8')
    _, picked_sparse, _ = select_candidates(in_sparse, now=NOW)
    assert len(picked_sparse) == brief_gen.CHANNEL_MIN_FLOOR == 6
    assert picked_sparse[0]['channel_slug'] == 'tech-ai'
    assert sum(1 for c in picked_sparse if c['source_id'] == 'android-authority') == 5

    # 场景 C：博主低产场景（1 条 blog + 25 条单账号 X）-> 第 3 轮只补到 12 条即止，绝不凑满 40
    in_sparse_b = tmp_path / 'in-sparse-b'
    in_sparse_b.mkdir()
    posts_sparse = [
        _blogger_post(1, hours_ago=8, platform='blog', author='低产博客主'),
        *[
            _blogger_post(
                10 + i,
                hours_ago=1 + i * 0.2,
                platform='x',
                author='单高频X号',
                extra={
                    'id': f'x-single:{i}',
                    'source_id': 'x-single',
                    'blogger': {'platform': 'x', 'handle': 'single', 'display_name': '单高频X号'},
                },
            )
            for i in range(1, 26)
        ],
    ]
    (in_sparse_b / 'bloggers.json').write_text(json.dumps(_envelope(posts_sparse, 'bloggers'), ensure_ascii=False), encoding='utf-8')
    picked_sparse_b, _, _ = select_candidates(in_sparse_b, now=NOW)
    assert len(picked_sparse_b) == brief_gen.BLOGGER_MIN_FLOOR == 12
    assert picked_sparse_b[0]['platform_id'] == 'blog'


def test_prc_intra_bucket_corroborated_highlight_takes_precedence_over_newer_non_highlight(tmp_path):
    """红队③：同频道桶内，时间更早的互证重点条目严格排在时间更新的普通条目之前，且保留时间/ID 确定性排序。"""
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    same_time = (NOW - timedelta(hours=3)).isoformat()
    news = [
        _channel_news(
            1,
            channel='tech-ai',
            source_id='github-blog',
            source_name='科技源甲',
            hours_ago=1,
            title='较新普通科技新闻',
            summary='这是一条较新但没有互证重点标记的普通科技新闻中文摘要内容。',
        ),
        _channel_news(
            2,
            channel='tech-ai',
            source_id='nasa-earth',
            source_name='科技源乙',
            hours_ago=10,
            title='较早但有互证重点标记的科技新闻',
            summary='这是一条发布时间更早但带有互证重点标记的重要科技新闻中文摘要。',
            extra={'highlight': True},
        ),
        _channel_news(
            3,
            channel='tech-ai',
            source_id='mit-news-ai',
            source_name='科技源丙',
            title='同时间普通新闻 A',
            summary='这是同时间发布的普通科技新闻甲，用于校验 item_id 倒序 tie-breaker。',
            extra={'id': 'mit-news-ai:2001', 'published_at': same_time},
        ),
        _channel_news(
            4,
            channel='tech-ai',
            source_id='ieee-spectrum',
            source_name='科技源丁',
            title='同时间普通新闻 B',
            summary='这是同时间发布的普通科技新闻乙，用于校验 item_id 倒序 tie-breaker。',
            extra={'id': 'ieee-spectrum:2009', 'published_at': same_time},
        ),
    ]
    (in_dir / 'ingest.json').write_text(json.dumps(_envelope(news, 'ingest'), ensure_ascii=False), encoding='utf-8')

    _, picked_channels, _ = select_candidates(in_dir, now=NOW)
    assert [c['item_id'] for c in picked_channels] == [
        'nasa-earth:1002',    # highlight=True 即使更早仍排桶首
        'github-blog:1001',   # 次之按时间倒序
        'mit-news-ai:2001',   # 同时间按 item_id 倒序 ('mit-news-ai:2001' > 'ieee-spectrum:2009')
        'ieee-spectrum:2009',
    ]


def test_prc_short_snippet_demoted_not_deleted_and_ignores_long_title(tmp_path):
    """红队④：短 snippet 降权不删除；仅检 snippet（忽略长 title），去 URL/@/emoji 后 <12 排桶尾且低量池全入池。"""
    # 直接校验有效长度计算：URL / @提及 / emoji / 空白均剥离，紧邻 URL 的中文保留
    assert brief_gen._effective_snippet_length('好棒 https://t.co/abc www.demo.test @openai 🔥🚀👍') == 2
    assert brief_gen._effective_snippet_length('https://example.test/x @user_1 😂❤️🇨🇳') == 0
    assert brief_gen._effective_snippet_length('www.example.test/a这是紧挨链接的中文评论十四字') == 14
    assert brief_gen._is_short_snippet('12345678901') is True
    assert brief_gen._is_short_snippet('123456789012') is False

    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    posts = [
        # 极新、标题很长（>25 字），但 snippet 去 URL/@/emoji 后仅 3 字 -> 必须降权排桶尾
        _blogger_post(
            1,
            hours_ago=1,
            platform='x',
            author='短摘博主甲',
            title='这是一条看起来信息量极高的超长派生标题超过二十五个中文字符',
            summary='太强了 https://example.test/demo @karpathy 🔥🔥🔥',
            body='太强了 https://example.test/demo @karpathy 🔥🔥🔥',
        ),
        # 极新、标题很长，但 summary/body 均无有效中文摘录（纯链接+@+emoji 被 public_text 置空）-> 仅检 snippet，必须降权
        _blogger_post(
            2,
            hours_ago=1.5,
            platform='x',
            author='短摘博主乙',
            title='另一条超长中文标题用于检验绝不能拿标题冒充合格摘录长度',
            summary='https://example.test/only-link @alice 🚀',
            body='',
        ),
        # 较早，但 snippet 有效长度 >= 12 -> 正常组，必须排在两条短 snippet 前面
        _blogger_post(
            3,
            hours_ago=10,
            platform='x',
            author='正常博主丙',
            title='较早正常帖',
            summary='这是一条发布时间更早但内容扎实完整的中文工程技术分析摘要。',
            body='这是一条发布时间更早但内容扎实完整的中文工程技术分析摘要。',
        ),
    ]
    (in_dir / 'bloggers.json').write_text(json.dumps(_envelope(posts, 'bloggers'), ensure_ascii=False), encoding='utf-8')
    picked, _, _ = select_candidates(in_dir, now=NOW)
    # 三条全部入池（绝不删除），且正常 snippet 严格排前，两条短 snippet 按时间倒序排桶尾
    assert [p['item_id'] for p in picked] == [
        'x-synth_author_3:3',
        'x-synth_author_1:1',
        'x-synth_author_2:2',
    ]

    # 稀疏电报池全部为短 snippet：绝不删除，3 条全部保留
    in_tg = tmp_path / 'in-tg'
    in_tg.mkdir()
    tg_posts = [
        _blogger_post(
            i,
            hours_ago=i,
            platform='telegram',
            author=f'电报号{i}',
            title=f'电报短帖第 {i} 条标题',
            summary=f'快讯{i} https://t.me/demo/{i} ⚡',
            body=f'快讯{i} https://t.me/demo/{i} ⚡',
        )
        for i in range(1, 4)
    ]
    (in_tg / 'bloggers.json').write_text(json.dumps(_envelope(tg_posts, 'bloggers'), ensure_ascii=False), encoding='utf-8')
    tg_picked, _, _ = select_candidates(in_tg, now=NOW)
    assert len(tg_picked) == 3


def test_prc_unknown_buckets_sorted_lexicographically_and_input_order_invariant(tmp_path):
    """红队⑤：未知平台/频道按 ID 字典序排在常量末；输入乱序下输出 100% 确定性一致。"""
    # 核对模块常量完整覆盖现役全部平台与 5 频道
    from rebang.contract import schema as contract_schema

    active_platforms = {p['id'] for p in contract_schema.load_bloggers()['platforms']}
    active_channels = {c['slug'] for c in contract_schema.load_channels()['channels']}
    assert active_platforms.issubset(set(brief_gen.BLOGGER_BUCKET_ORDER))
    assert active_channels.issubset(set(brief_gen.CHANNEL_BUCKET_ORDER))

    posts = [
        _blogger_post(1, hours_ago=2, platform='x', author='已知X'),
        _blogger_post(2, hours_ago=2, platform='weibo', author='已知微博'),
        _blogger_post(3, hours_ago=2, platform='blog', author='已知Blog'),
        _blogger_post(4, hours_ago=2, platform='wechat', author='已知公众号'),
    ]
    news = [
        _channel_news(1, channel='current', source_id='cna-world', source_name='时事源', hours_ago=2),
        _channel_news(2, channel='digital', source_id='macrumors', source_name='数码源', hours_ago=2),
        _channel_news(3, channel='tech-ai', source_id='mit-news-ai', source_name='科技源', hours_ago=2),
        _channel_news(4, channel='finance', source_id='chattymoney', source_name='财经源', hours_ago=2),
    ]

    results = []
    for variant, (p_list, n_list) in enumerate([
        (posts, news),
        (list(reversed(posts)), list(reversed(news))),
        ([posts[2], posts[0], posts[3], posts[1]], [news[3], news[0], news[2], news[1]]),
    ]):
        in_dir = tmp_path / f'v{variant}'
        in_dir.mkdir()
        (in_dir / 'bloggers.json').write_text(json.dumps(_envelope(p_list, 'bloggers'), ensure_ascii=False), encoding='utf-8')
        (in_dir / 'ingest.json').write_text(json.dumps(_envelope(n_list, 'ingest'), ensure_ascii=False), encoding='utf-8')
        b_out, c_out, _ = select_candidates(in_dir, now=NOW)
        results.append(([b['platform_id'] for b in b_out], [b['item_id'] for b in b_out],
                        [c['channel_slug'] for c in c_out], [c['item_id'] for c in c_out]))

    assert results[0] == results[1] == results[2]
    assert results[0][0] == ['blog', 'wechat', 'weibo', 'x']
    assert results[0][2] == ['tech-ai', 'finance', 'digital', 'current']

    # 未知 platform_id / channel_slug 直接验证采样器：按 ID 字典序排在固定常量末尾且输入乱序无关
    t = NOW - timedelta(hours=2)
    b_records = [
        {'item_id': 'pz:1', 'platform_id': 'z_plat', 'author': 'Z', 'snippet': '这是一条未知平台博主的完整中文摘要内容。', '_moment': t},
        {'item_id': 'pa:1', 'platform_id': 'a_plat', 'author': 'A', 'snippet': '这是一条未知平台博主的完整中文摘要内容。', '_moment': t},
        {'item_id': 'px:1', 'platform_id': 'x', 'author': 'X', 'snippet': '这是一条已知平台博主的完整中文摘要内容。', '_moment': t},
        {'item_id': 'pb:1', 'platform_id': 'blog', 'author': 'B', 'snippet': '这是一条已知平台博主的完整中文摘要内容。', '_moment': t},
        {'item_id': 'pm:1', 'platform_id': 'm_plat', 'author': 'M', 'snippet': '这是一条未知平台博主的完整中文摘要内容。', '_moment': t},
    ]
    b_variants = []
    for perm in (b_records, list(reversed(b_records)), [b_records[2], b_records[0], b_records[4], b_records[1], b_records[3]]):
        sampled = brief_gen._sample_round_robin(
            perm,
            bucket_key_fn=lambda r: r['platform_id'],
            entity_key_fn=lambda r: f"{r['platform_id']}:{r['author']}",
            bucket_order=brief_gen.BLOGGER_BUCKET_ORDER,
            max_total=brief_gen.MAX_BLOGGER_CANDIDATES,
            round1_per_bucket=brief_gen.BLOGGER_ROUND1_PER_BUCKET,
            per_entity_cap=brief_gen.MAX_BLOGGER_PER_AUTHOR,
            round3_floor=brief_gen.BLOGGER_MIN_FLOOR,
        )
        b_variants.append([r['platform_id'] for r in sampled])
    assert b_variants[0] == b_variants[1] == b_variants[2] == ['blog', 'x', 'a_plat', 'm_plat', 'z_plat']

    ch_records = [
        {'item_id': 'sz:1', 'channel_slug': 'z-chan', 'source_id': 'sz', 'snippet': '这是一条未知频道的完整中文摘要内容。', '_moment': t},
        {'item_id': 'sa:1', 'channel_slug': 'a-chan', 'source_id': 'sa', 'snippet': '这是一条未知频道的完整中文摘要内容。', '_moment': t},
        {'item_id': 'cur:1', 'channel_slug': 'current', 'source_id': 'cna-world', 'snippet': '这是一条时事频道的完整中文摘要内容。', '_moment': t},
        {'item_id': 'tech:1', 'channel_slug': 'tech-ai', 'source_id': 'mit-news-ai', 'snippet': '这是一条科技频道的完整中文摘要内容。', '_moment': t},
        {'item_id': 'sm:1', 'channel_slug': 'm-chan', 'source_id': 'sm', 'snippet': '这是一条未知频道的完整中文摘要内容。', '_moment': t},
    ]
    ch_variants = []
    for perm in (ch_records, list(reversed(ch_records)), [ch_records[2], ch_records[0], ch_records[4], ch_records[1], ch_records[3]]):
        sampled = brief_gen._sample_round_robin(
            perm,
            bucket_key_fn=lambda r: r['channel_slug'],
            entity_key_fn=lambda r: r['source_id'],
            bucket_order=brief_gen.CHANNEL_BUCKET_ORDER,
            max_total=brief_gen.MAX_CHANNEL_CANDIDATES,
            round1_per_bucket=brief_gen.CHANNEL_ROUND1_PER_BUCKET,
            per_entity_cap=brief_gen.MAX_CHANNEL_PER_SOURCE,
            round3_floor=brief_gen.CHANNEL_MIN_FLOOR,
        )
        ch_variants.append([r['channel_slug'] for r in sampled])
    assert ch_variants[0] == ch_variants[1] == ch_variants[2] == ['tech-ai', 'current', 'a-chan', 'm-chan', 'z-chan']


def test_prc_prompt_keeps_legacy_anchors_and_adds_four_editorial_rules():
    """红队⑥：Prompt 保持 deepseek-flash、竹新社/绝不能拿来填 channels，并包含新增 4 条编辑纪律要点。"""
    assert MODEL == 'deepseek-flash'
    assert brief_gen.MODEL == 'deepseek-flash'
    prompt = brief_gen.SYSTEM_PROMPT
    assert '竹新社' in prompt
    assert '绝不能拿来填 channels' in prompt
    # 规则 1：平台与频道分散
    assert '不同平台' in prompt and '不同频道' in prompt and '时事频道最多 1 条' in prompt
    # 规则 2：同事件只选 1 条
    assert '同事件只选 1 条' in prompt and '信息最完整的 1 条' in prompt
    # 规则 3：严格忠实单条出处
    assert '严格忠实单条出处' in prompt and 'title/snippet' in prompt and '张冠李戴' in prompt and 'overview 只概括已选条目' in prompt
    # 规则 4：自然中文且控长
    assert '自然中文' in prompt and '40-80 字' in prompt and '不扩写' in prompt and '不编造' in prompt


def test_prc_biased_model_output_is_never_rejected_and_overflow_trim_still_works(tmp_path):
    """红队⑦：程序侧只统计分布、绝不因单平台/单频道偏科拒稿，且 PR #209 尾序截断零回归（零真实 API 调用）。"""
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    posts = [
        *[
            _blogger_post(
                i,
                hours_ago=i,
                platform='x',
                author=f'X博主{i}',
                extra={
                    'id': f'x-b{i}:{i}',
                    'source_id': f'x-b{i}',
                    'blogger': {'platform': 'x', 'handle': f'b{i}', 'display_name': f'X博主{i}'},
                },
            )
            for i in range(1, 13)
        ],
        _blogger_post(90, hours_ago=1, platform='blog', author='博客主'),
        _blogger_post(91, hours_ago=1, platform='wechat', author='公众号主'),
    ]
    current_sources = ['cna-world', 'bbc-world', 'guardian-world', 'dw-world', 'npr-world']
    news = [
        *[
            _channel_news(
                i,
                channel='current',
                source_id=sid,
                source_name=f'时事源{i}',
                hours_ago=i,
            )
            for i, sid in enumerate(current_sources, 1)
        ],
        _channel_news(90, channel='tech-ai', source_id='mit-news-ai', source_name='科技源', hours_ago=1),
        _channel_news(91, channel='finance', source_id='chattymoney', source_name='财经源', hours_ago=1),
    ]
    (in_dir / 'bloggers.json').write_text(json.dumps(_envelope(posts, 'bloggers'), ensure_ascii=False), encoding='utf-8')
    (in_dir / 'ingest.json').write_text(json.dumps(_envelope(news, 'ingest'), ensure_ascii=False), encoding='utf-8')

    # 模型刻意只选 X 平台（11 条，触发 PR #209 截断到 9 条）和仅选 current 频道（4 条，触发截断到 3 条）
    def biased_overflow_caller(payload, timeout):
        x_only = [b for b in payload['bloggers'] if b['platform'] == 'X']
        cur_only = [c for c in payload['channels'] if c['channel'] == '时事']
        assert len(x_only) >= 11 and len(cur_only) >= 4
        return _make_reply_with_counts({'bloggers': x_only, 'channels': cur_only}, [5, 6], n_channels=4), {
            'prompt_tokens': 1000,
            'completion_tokens': 500,
        }

    res = generate_brief(
        in_dir=in_dir,
        archive_dir=tmp_path / 'archive',
        state_dir=tmp_path / 'state',
        log_path=tmp_path / 'brief.jsonl',
        now=NOW,
        caller=biased_overflow_caller,
    )
    assert res['status'] == 'ok', res
    assert res['blogger_count'] == 9
    assert res['channel_count'] == 3
    assert len(res['dropped_misplaced']) == 3  # 2 条超限博主 + 1 条超限频道
    assert res['selected_blogger_platforms'] == {'x': 9}
    assert res['selected_channel_slugs'] == {'current': 3}
    saved = json.loads((tmp_path / 'archive' / '2026-12-07.json').read_text(encoding='utf-8'))
    assert validate_brief_document(saved, expected_date='2026-12-07') == saved


def test_prc_channel_caps_by_source_id_even_when_source_name_collides(tmp_path):
    """红队⑧：频道按 source_id 封顶 <=2（即使不同 source_id 恰好同名也不误合并）。"""
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    news = [
        *[_channel_news(i, channel='tools', source_id='google-blog', source_name='同名快讯', hours_ago=i) for i in range(1, 5)],
        *[_channel_news(10 + i, channel='tools', source_id='openai-blog', source_name='同名快讯', hours_ago=i) for i in range(1, 5)],
        *[_channel_news(20 + i, channel='finance', source_id='chattymoney', source_name='财经一', hours_ago=i) for i in range(1, 3)],
        *[_channel_news(30 + i, channel='tech-ai', source_id='mit-news-ai', source_name='科技一', hours_ago=i) for i in range(1, 3)],
    ]
    (in_dir / 'ingest.json').write_text(json.dumps(_envelope(news, 'ingest'), ensure_ascii=False), encoding='utf-8')
    _, picked, _ = select_candidates(in_dir, now=NOW)
    by_sid: dict[str, int] = {}
    for c in picked:
        by_sid[c['source_id']] = by_sid.get(c['source_id'], 0) + 1
    assert by_sid['google-blog'] == 2
    assert by_sid['openai-blog'] == 2
    assert len(picked) == 8

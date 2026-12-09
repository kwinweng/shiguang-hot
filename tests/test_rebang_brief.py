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
        _channel_news(1, channel='tech-ai', source_id='google-blog', source_name='合成科技联播'),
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
            'channel': 'tech-ai',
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


def test_app_css_brief_section_adds_zero_new_css_variables():
    css = (ROOT / 'web-v11/app.css').read_text(encoding='utf-8')
    marker = '每日简报（#/brief'
    assert marker in css
    brief_css = css.split(marker, 1)[1]
    assert not re.search(r'--[a-zA-Z0-9_-]+\s*:', brief_css), '每日简报样式禁止新增 CSS 变量'

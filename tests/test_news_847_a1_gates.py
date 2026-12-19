"""item:847 PR-847-A1 regression & red-team tests (pure offline, synthetic fixtures only).

Covers:
- B1: gate-only blocks_gate_text / blocks_public_ok for <pre> + anti-bypass guards + zero blocks_text() drift
- B2: login-wall regex word boundaries & wall-only phrases in rebang.extract._looks_like_gate
- B3: kimi-blog short proper title deadlock fix via _repo_title composition with zero gate relaxation
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy

import pytest
from bs4 import BeautifulSoup

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import (
    article_blocks_binding,
    blocks_gate_text,
    blocks_public_ok,
    chinese_text,
    compose_proper_web_title,
    is_proper_title_echo,
    is_short_proper_web_title,
    native_body,
    needs_translation,
    orig_text_payload,
    public_item,
    public_text,
    site_item,
)
from rebang.extract import _looks_like_gate, extract_html
from rebang.ingest.core import apply_translation
from tests.rebang_site_testdata import news


ZH_PROSE_P1 = (
    '本文系统介绍了如何在生产环境中配置多步工具调用与结构化输出流程，并结合合成基准用例演示了超时控制、'
    '失败重试与上下文窗口裁剪的关键实践，帮助工程团队稳定落地大模型应用。'
)
ZH_PROSE_P2 = (
    '在完成本地离线验证后，开发团队可以将上述配置接入持续集成流水线，并在每次提交前自动核对返回字段、'
    '错误分支与性能指标，确保接口升级不会破坏既有业务契约。'
)
COOKBOOK_PY = '\n'.join([
    'import anthropic',
    '',
    '# Initialize the Anthropic client with your API key from the environment.',
    'client = anthropic.Anthropic()',
    '',
    '# Send a structured request to Claude and inspect the returned payload.',
    'response = client.messages.create(',
    '    model="claude-3-5-sonnet-20241022",',
    '    max_tokens=1024,',
    '    messages=[{"role": "user", "content": "Summarize quarterly architecture changes."}],',
    ')',
    'print(response.content[0].text)',
])
COOKBOOK_JSON = '\n'.join([
    '{',
    '  "tool": "search_docs",',
    '  "description": "Search the internal knowledge base and return matching passages.",',
    '  "max_results": 5',
    '}',
])
COOKBOOK_SH = '\n'.join([
    '# Install dependencies and run the offline evaluation script.',
    'uv pip install anthropic',
    'export ANTHROPIC_API_KEY="synthetic-demo-key"',
    'python3 eval.py --model claude-sonnet --limit 20',
])


def _store_key(item):
    base = item['id'] + '\n' + item['title'] + '\n' + item['summary'] + '\n' + (item.get('body') or '')
    qtext = ((item.get('quote') or {}).get('text') or '') if isinstance(item.get('quote'), dict) else ''
    return hashlib.sha1((base + '\n' + qtext if qtext else base).encode('utf-8')).hexdigest()[:16]


def _article_item(source_id, channel, n, *, title, summary, blocks, lang='en', url=None):
    item = news(
        source_id, channel, n,
        url=url or f'https://example.invalid/{source_id}/{n}',
        title=title,
        summary=summary,
        lang=lang,
    )
    item['blocks'] = deepcopy(blocks)
    item['body'] = blocks_text(blocks)
    item['web_body_source'] = 'article'
    return item


# ===========================================================================
# B1: <pre> gate projection + anti-bypass hard guards + zero blocks_text drift
# ===========================================================================

def test_b1_positive_cookbook_with_python_json_shell_pre_passes_all_gates(tmp_path):
    source_blocks = [
        {'type': 'p', 'text': 'This guide explains how to configure structured tool calling in production workflows.'},
        {'type': 'pre', 'text': COOKBOOK_PY},
        {'type': 'pre', 'text': COOKBOOK_JSON},
        {'type': 'pre', 'text': COOKBOOK_SH},
        {'type': 'p', 'text': 'After local verification, teams can wire these checks into continuous integration.'},
    ]
    item = _article_item(
        'claude-cookbooks', 'tools', 84701,
        title='Structured Tool Calling Cookbook',
        summary='A practical walkthrough for structured tool calling.',
        blocks=source_blocks,
    )
    mapping = {
        item['title']: '结构化工具调用实战手册',
        item['summary']: '介绍如何在生产环境中落地结构化工具调用流程。',
        item['body']: f'{ZH_PROSE_P1}\n\n{ZH_PROSE_P2}',
        source_blocks[0]['text']: ZH_PROSE_P1,
        source_blocks[4]['text']: ZH_PROSE_P2,
    }
    seen_blocks = []

    def fake_tr(texts, _lang, kinds=None):
        for text, kind in zip(texts, kinds or [None] * len(texts)):
            if kind == 'web:block':
                seen_blocks.append(text)
        return [mapping[t] for t in texts]

    assert apply_translation([item], (fake_tr, 'test'), tmp_path) == 1
    assert COOKBOOK_PY not in seen_blocks
    assert COOKBOOK_JSON not in seen_blocks
    assert COOKBOOK_SH not in seen_blocks
    assert item['translation']['blocks_source']
    assert len(item['translation']['blocks']) == 5

    site = site_item(item)
    push = public_item(item)
    assert site is not None and push is not None
    assert [b['type'] for b in site['blocks']] == ['p', 'pre', 'pre', 'pre', 'p']
    assert site['blocks'][1]['text'] == COOKBOOK_PY
    assert site['blocks'] == push['translation']['blocks']
    # Frontend body must stay blocks_text(blocks) without injected ``` fences.
    assert site['body'] == push['translation']['body'] == blocks_text(site['blocks'])
    assert '```' not in site['body']

    orig = orig_text_payload(item, site)
    assert orig is not None
    assert len(orig['texts']) == 5


def test_b1_positive_zh_hint_native_and_translated_title_with_pre():
    blocks = [
        {'type': 'p', 'text': ZH_PROSE_P1},
        {'type': 'pre', 'text': COOKBOOK_PY},
        {'type': 'p', 'text': ZH_PROSE_P2},
    ]
    # 1) Pure native zh_hint article with Python cookbook <pre>
    native = _article_item(
        'openai-dev-blog', 'tools', 84702,
        title='使用工具调用构建工程智能体',
        summary='详解工具调用配置与本地验证流程。',
        blocks=blocks,
        lang='zh',
    )
    assert native_body(native) is True
    assert needs_translation(native) is False
    pub_site = site_item(native)
    pub_push = public_item(native)
    assert pub_site is not None and pub_push is not None
    assert pub_site['translated'] is False
    assert pub_site['blocks'][1]['text'] == COOKBOOK_PY

    # 2) zh_hint article with English title (enters strict branch in site_item) + native Chinese body with <pre>
    mixed_title = _article_item(
        'openai-dev-blog', 'tools', 84703,
        title='How to Build Reliable Agent Workflows',
        summary='详解工具调用配置与本地验证流程。',
        blocks=blocks,
        lang='zh',
    )
    mixed_title['translated'] = True
    mixed_title['translation'] = {
        'title': '如何构建可靠的智能体工作流',
        'summary': mixed_title['summary'],
        'engine': 'test',
        'label': '机器翻译',
    }
    strict_site = site_item(mixed_title)
    assert strict_site is not None
    assert strict_site['title'] == '如何构建可靠的智能体工作流'
    assert strict_site['blocks'][1]['text'] == COOKBOOK_PY


def test_b1_negative_anti_bypass_prose_disguised_as_pre_rejected(tmp_path):
    english_news_pre = '\n'.join([
        'OpenAI announced today that its newest reasoning model will be available to developers starting next week.',
        'The company said the update improves coding accuracy and reduces latency across complex workflows.',
        'Industry analysts noted that competition among frontier labs has intensified rapidly over the past quarter.',
    ])
    single_line_prose_pre = (
        'Anthropic has released a new model update that significantly improves agentic coding performance '
        'and long-context reasoning across enterprise software engineering benchmarks.'
    )
    commented_prose_pre = '\n'.join([
        '# OpenAI announced today that its newest reasoning model will be available to developers starting next week.',
        '# The company said the update improves coding accuracy and reduces latency across complex workflows.',
        '# Industry analysts noted that competition among frontier labs has intensified rapidly over the past quarter.',
    ])
    hybrid_prose_pre = '\n'.join([
        'x = 1',
        'y = 2',
        'OpenAI announced today that its newest reasoning model will be available to developers starting next week. '
        'The company said the update improves coding accuracy and reduces latency across complex workflows.',
    ])
    equals_in_prose_pre = (
        'The company announced that latency = 50ms while accuracy improved significantly across all enterprise benchmarks.'
    )

    for idx, bad_pre in enumerate([
        english_news_pre,
        single_line_prose_pre,
        commented_prose_pre,
        hybrid_prose_pre,
        equals_in_prose_pre,
    ], 1):
        blocks = [
            {'type': 'p', 'text': ZH_PROSE_P1},
            {'type': 'pre', 'text': bad_pre},
            {'type': 'p', 'text': ZH_PROSE_P2},
        ]
        assert blocks_public_ok(blocks) is False, f'disguised prose variant #{idx} must be blocked'

        # End-to-end verification: apply_translation must reject blocks and fall back / block leakage.
        src_blocks = [
            {'type': 'p', 'text': 'Opening summary about the model launch.'},
            {'type': 'pre', 'text': bad_pre},
            {'type': 'p', 'text': 'Closing remarks about enterprise adoption.'},
        ]
        item = _article_item(
            'anthropic-official', 'tools', 84710 + idx,
            title=f'Synthetic Launch {idx}',
            summary='Short English summary.',
            blocks=src_blocks,
        )
        fallback_zh = '完整中文降级正文汇总了发布核心信息与技术指标。'
        mapping = {
            item['title']: f'合成发布报道 {idx}',
            item['summary']: '简短中文摘要。',
            item['body']: fallback_zh,
            src_blocks[0]['text']: ZH_PROSE_P1,
            src_blocks[2]['text']: ZH_PROSE_P2,
        }
        assert apply_translation([item], (lambda texts, *_: [mapping[t] for t in texts], 'test'), tmp_path / f'c{idx}') == 1
        assert 'blocks' not in item['translation']
        site = site_item(item)
        push = public_item(item)
        assert site is not None and push is not None
        assert site['blocks'] == []
        assert site['body'] == fallback_zh
        assert 'announced' not in json.dumps(site, ensure_ascii=False).lower()
        assert 'released a new model' not in json.dumps(site, ensure_ascii=False).lower()


def test_b1_negative_pure_pre_short_chinese_and_internal_fence_fail_closed():
    # ② Pure <pre> with no Chinese -> rejected
    assert blocks_public_ok([{'type': 'pre', 'text': COOKBOOK_PY}]) is False

    # ③ Only ~20 Han chars in non-pre + large Cookbook <pre> -> rejected (< 80 Han threshold)
    short_zh_blocks = [
        {'type': 'p', 'text': '这是一段仅有二十个汉字的简短中文导语。'},
        {'type': 'pre', 'text': COOKBOOK_PY},
    ]
    assert blocks_public_ok(short_zh_blocks) is False

    # ④ <pre> containing internal ``` followed by English prose -> fail-closed rejected
    single_fence_escape = '\n'.join([
        'print("ok")',
        '```',
        'This untranslated English sentence tries to escape after an internal closing fence.',
    ])
    assert blocks_public_ok([
        {'type': 'p', 'text': ZH_PROSE_P1},
        {'type': 'pre', 'text': single_fence_escape},
        {'type': 'p', 'text': ZH_PROSE_P2},
    ]) is False

    # ④b <pre> containing TWO internal ``` lines trying to re-open a fence around English prose -> fail-closed rejected
    double_fence_escape = '\n'.join([
        'x = 1',
        '```',
        '```',
        'This untranslated English paragraph is hidden between two fences inside a pre block.',
    ])
    assert blocks_public_ok([
        {'type': 'p', 'text': ZH_PROSE_P1},
        {'type': 'pre', 'text': double_fence_escape},
        {'type': 'p', 'text': ZH_PROSE_P2},
    ]) is False

    # ④c R1 Blocker 1 regression: single <pre> wrapping English news inside ```...``` (would bypass public_text(blocks_text))
    wrapped_fence_escape = '\n'.join([
        'x = 1',
        '```',
        'OpenAI announced today that its newest reasoning model will be available to developers starting next week.',
        'The company said the update improves coding accuracy and reduces latency across complex workflows.',
        '```',
        'y = 2',
    ])
    assert blocks_public_ok([
        {'type': 'p', 'text': '中文导语。'},
        {'type': 'pre', 'text': wrapped_fence_escape},
    ]) is False
    assert blocks_public_ok([
        {'type': 'p', 'text': ZH_PROSE_P1},
        {'type': 'pre', 'text': wrapped_fence_escape},
        {'type': 'p', 'text': ZH_PROSE_P2},
    ]) is False

    # ④d R1 Blocker 1 regression: three adjacent <pre> blocks ("x = 1\n```" / English prose / "```\ny = 2")
    assert blocks_public_ok([
        {'type': 'p', 'text': ZH_PROSE_P1},
        {'type': 'pre', 'text': 'x = 1\n```'},
        {'type': 'pre', 'text': 'OpenAI announced today that its newest reasoning model will be available to developers next week.'},
        {'type': 'pre', 'text': '```\ny = 2'},
        {'type': 'p', 'text': ZH_PROSE_P2},
    ]) is False
    # Also two <pre> blocks sandwiching an untranslated English <p> block via unclosed fences
    assert blocks_public_ok([
        {'type': 'p', 'text': ZH_PROSE_P1},
        {'type': 'pre', 'text': 'x = 1\n```'},
        {'type': 'p', 'text': 'OpenAI announced today that its newest reasoning model will be available to developers next week.'},
        {'type': 'pre', 'text': '```\ny = 2'},
        {'type': 'p', 'text': ZH_PROSE_P2},
    ]) is False


def test_b1_zero_historical_retranslation_and_binding_invariance(tmp_path):
    no_pre_blocks = [
        {'type': 'h', 'level': 2, 'text': 'Section Heading'},
        {'type': 'p', 'text': 'First paragraph with facts.'},
        {'type': 'ul', 'items': ['Item one', 'Item two']},
        {'type': 'ol', 'items': ['Step one', 'Step two']},
    ]
    with_pre_blocks = [
        {'type': 'p', 'text': 'Intro paragraph before code.'},
        {'type': 'pre', 'text': 'npm install example\necho "done"'},
        {'type': 'p', 'text': 'Outro paragraph after code.'},
    ]

    # blocks_text() output is untouched byte-for-byte (no ``` injected).
    expected_no_pre = 'Section Heading\n\nFirst paragraph with facts.\n\n• Item one\n\n• Item two\n\n1. Step one\n\n2. Step two'
    expected_with_pre = 'Intro paragraph before code.\n\nnpm install example\necho "done"\n\nOutro paragraph after code.'
    assert blocks_text(no_pre_blocks) == expected_no_pre
    assert blocks_text(with_pre_blocks) == expected_with_pre

    # blocks_gate_text() is byte-identical when no <pre> is present, and fences ONLY <pre>.
    assert blocks_gate_text(no_pre_blocks) == expected_no_pre
    assert blocks_gate_text(with_pre_blocks) == (
        'Intro paragraph before code.\n\n```\nnpm install example\necho "done"\n```\n\nOutro paragraph after code.'
    )

    # Pre-existing translations.json entry keyed by original body hits with ZERO translator calls.
    item = _article_item(
        'openai-blog', 'tools', 84720,
        title='Legacy Cached Code Post',
        summary='Legacy cached summary.',
        blocks=with_pre_blocks,
    )
    translated_blocks = [
        {'type': 'p', 'text': '代码前的历史中文导语。'},
        {'type': 'pre', 'text': 'npm install example\necho "done"'},
        {'type': 'p', 'text': '代码后的历史中文说明。'},
    ]
    binding = article_blocks_binding(item, translated_blocks)
    assert binding
    old_key = _store_key(item)
    (tmp_path / 'translations.json').write_text(json.dumps({
        old_key: {
            'title': '历史缓存代码文章',
            'summary': '历史缓存摘要。',
            'summary_source': item['summary'],
            'blocks': translated_blocks,
            'blocks_source': binding,
            'engine': 'deepseek',
        },
    }, ensure_ascii=False), encoding='utf-8')

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError('Legacy cached item must not trigger retranslation!')

    assert apply_translation([item], (fail_if_called, 'test'), tmp_path) == 1
    site = site_item(item)
    assert site is not None
    assert site['body'] == blocks_text(translated_blocks)
    assert site['blocks'] == translated_blocks


# ===========================================================================
# B2: Login-wall regex word boundaries & wall-only phrases
# ===========================================================================

def _html_page(title, body_paragraph):
    filler = (
        '这是一段用于满足正文抽取最小长度门槛的合成说明文本，涵盖了系统设计、缓存策略与测试流程的完整背景细节。' * 10
        if any('\u3400' <= ch <= '\u9fff' for ch in body_paragraph)
        else 'This synthetic technical article discusses system design, caching strategies, and verification workflows in detail. ' * 6
    )
    return f'<!doctype html><html><head><title>{title}</title></head><body><article><p>{body_paragraph}</p><p>{filler}</p></article></body></html>'


@pytest.mark.parametrize(('title', 'lead'), [
    ('Task Scheduling Guide', 'We start by assigning priorities to each worker queue in the cluster.'),
    ('Cache Architecture Notes', 'When designing a low-latency distributed cache, consistency trade-offs matter.'),
    ('Embedded Sensor Primer', 'The microcontroller reads voltage levels from its analog input pin every millisecond.'),
    ('Database Indexing', 'We store the full product catalog in a partitioned PostgreSQL cluster.'),
    ('Cryptography Basics', 'Every webhook payload includes an HMAC signature header verified before parsing.'),
    ('Passkey 登录实践指南', '本文详细介绍如何在现代 Web 应用中集成 Passkey 登录与无密码认证体验。'),
    ('企业身份治理', '我们在重构登录系统与账号安全审计链路时，将登录入口统一收敛到了单点网关。'),
    ('AWS Onboarding Walkthrough', 'Follow these steps to create an account in AWS console and configure IAM roles.'),
    ('开发工具上手教程', '开发者完成免费注册后即可在控制台创建沙箱实例并运行离线测试。'),
    ('SSO Architecture', 'This guide explains enterprise single sign-in flows and OAuth token rotation.'),
    ('Identity Settings', 'Administrators can configure Sign-in options and session timeouts in the console.'),
    ('Debugging Login Latency', 'Our engineering team traced login latency spikes to a cold connection pool.'),
])
def test_b2_normal_articles_not_false_positived_by_login_gate(title, lead):
    html = _html_page(title, lead)
    soup = BeautifulSoup(html, 'html.parser')
    assert _looks_like_gate(soup, lead) is False
    got = extract_html(html, 'https://tech.example.invalid/article')
    assert got is not None and lead in got['body']


@pytest.mark.parametrize(('title', 'lead'), [
    ('Subscriber Story', 'Please sign in to continue reading the full investigative report on our platform.'),
    ('Subscriber Story', 'Please log in to read this exclusive deep-dive analysis.'),
    ('Subscriber Story', 'Log-in to view the remaining sections of this technical benchmark.'),
    ('Subscriber Story', 'Sign-in to access full research datasets and charts.'),
    ('Subscriber Story', 'Create an account to continue reading unlimited articles this month.'),
    ('Subscriber Story', 'Create a free account to continue reading our technology coverage.'),
    ('Subscriber Story', 'Create a free account in seconds to read the full report.'),
    ('Sign in - IEEE Spectrum', 'Please sign in or create an account to read this IEEE Spectrum article.'),
    ('会员专享报道', '请先登录查看全文，获取完整技术评测数据。'),
    ('会员专享报道', '请登录后阅读全文，解锁完整行业调研数据与专家访谈实录。'),
    ('会员专享报道', '登录即可继续阅读本篇深度分析的剩余章节内容。'),
    ('会员专享报道', '请先登录解锁完整内容并下载配套代码。'),
    ('会员专享报道', '请注册后查看全文与完整图表数据。'),
    ('会员专享报道', '订阅后阅读全文内容并获取每周专题汇总。'),
    ('会员专享报道', '开通会员即可解锁全站深度专栏与离线下载功能。'),
    ('Paywall Notice', 'This story is behind a paywall for digital subscribers.'),
    ('登录 - 某站点', '请输入手机号与验证码以进入个人中心。'),
])
def test_b2_real_login_and_paywall_gates_still_blocked(title, lead):
    html = _html_page(title, lead)
    soup = BeautifulSoup(html, 'html.parser')
    assert _looks_like_gate(soup, lead) is True
    assert extract_html(html, 'https://gated.example.invalid/story') is None


# ===========================================================================
# B3: kimi-blog short proper title deadlock fix (zero gate relaxation!)
# ===========================================================================

def test_b3_gates_remain_strict_for_bare_english_titles():
    assert public_text('Kimi K2') is False
    assert chinese_text('Kimi K2') is False
    assert public_text('GLM-5V-Turbo') is False
    assert chinese_text('GLM-5V-Turbo') is False
    # True proper brand/model identifiers with strong structural signals
    for good_title in (
        'Kimi K2',
        'GLM-5V-Turbo',
        'Qwen3-Max',
        'Kimi K2 Thinking',
        'Claude Code 2.0',
        'DeepSeek',
        'OpenAI',
        'ChatGPT',
    ):
        assert is_short_proper_web_title(good_title) is True, good_title
    # Ordinary short English headlines, verb headlines, ALL-CAPS, bare years, clauses, and >=6-word titles -> False
    for bad_title in (
        'Breaking News Today',
        'Stocks Fall Sharply',
        'Elon Musk Fired',
        'Market Update',
        'Big News',
        'War In Ukraine',
        'BREAKING NEWS TODAY',
        '2026 Market Update',
        'OpenAI Launches New Agent',
        'OpenAI Launches New Model',
        'OpenAI Cuts Staff Today',
        'How we built an agent',
        'OpenAI Announces Major New Frontier Model',
        'Alpha Beta Gamma Delta Epsilon Zeta',
    ):
        assert is_short_proper_web_title(bad_title) is False, bad_title


def test_b3_positive_kimi_short_proper_title_with_summary_unblocks_body_and_composes(tmp_path):
    source_blocks = [
        {'type': 'p', 'text': 'We introduce Kimi K2, an open mixture-of-experts model built for agentic intelligence.'},
        {'type': 'p', 'text': 'The model demonstrates strong results on coding, tool use, and reasoning benchmarks.'},
    ]
    item = _article_item(
        'kimi-blog', 'tools', 84730,
        title='Kimi K2',
        summary='Open agentic intelligence with trillion-parameter MoE architecture.',
        blocks=source_blocks,
        url='https://www.kimi.com/blog/kimi-k2',
    )
    zh_summary = '面向智能体时代的万亿参数开源混合专家模型，强化代码与工具调用能力。完整技术细节见正文。'
    zh_p1 = '我们正式发布万亿参数开源混合专家模型 Kimi K2，面向复杂智能体任务与工程实践场景。'
    zh_p2 = '该模型在代码生成、工具调用与多步推理基准评测中均取得显著提升。'
    mapping = {
        'Kimi K2': 'Kimi K2',  # Translator echoes brand name verbatim.
        item['summary']: zh_summary,
        source_blocks[0]['text']: zh_p1,
        source_blocks[1]['text']: zh_p2,
    }
    calls = []

    def fake_tr(texts, _lang, kinds=None):
        calls.append((list(texts), list(kinds or [])))
        return [mapping[t] for t in texts]

    # Run 1: title echo is accepted -> body blocks ARE queued and translated (no deadlock!).
    assert apply_translation([item], (fake_tr, 'test'), tmp_path) == 1
    assert item['translated'] is True
    assert item['translation']['title'] == 'Kimi K2'
    assert item['translation']['blocks_source']
    assert any('web:block' in kinds for _, kinds in calls)

    # Run 2: cached proper-title echo is preserved with ZERO repeat translator calls.
    item_run2 = _article_item(
        'kimi-blog', 'tools', 84730,
        title='Kimi K2',
        summary='Open agentic intelligence with trillion-parameter MoE architecture.',
        blocks=source_blocks,
        url='https://www.kimi.com/blog/kimi-k2',
    )
    assert apply_translation(
        [item_run2],
        (lambda *_: pytest.fail('Cached Kimi K2 item must not re-invoke translator'), 'test'),
        tmp_path,
    ) == 1

    # Public projections compose '<orig_title> · <first Chinese sentence>' and pass all gates!
    push = public_item(item)
    site = site_item(item)
    assert push is not None and site is not None
    expected_title = 'Kimi K2 · 面向智能体时代的万亿参数开源混合专家模型，强化代码与工具调用能力'
    assert site['title'] == expected_title
    assert site['translation']['title'] == expected_title
    assert push['translation']['title'] == expected_title
    assert public_text(site['title']) is True
    assert chinese_text(site['title']) is True

    # orig_text_payload still keeps original source title.
    orig = orig_text_payload(item, site)
    assert orig is not None and orig['title'] == 'Kimi K2'


def test_b3_positive_short_proper_title_with_empty_summary_uses_translated_first_paragraph(tmp_path):
    """html_list sources (like kimi-blog) emit summary='' — title composition must fall back to translated body."""
    source_blocks = [
        {'type': 'p', 'text': 'GLM-5V-Turbo introduces faster multimodal understanding for real-time agents.'},
        {'type': 'p', 'text': 'Developers can deploy the model with lower latency and improved visual grounding.'},
    ]
    item = _article_item(
        'kimi-blog', 'tools', 84731,
        title='GLM-5V-Turbo',
        summary='',
        blocks=source_blocks,
        url='https://www.kimi.com/blog/glm-5v-turbo',
    )
    zh_p1 = 'GLM-5V-Turbo 带来更高速的多模态理解能力，面向实时智能体交互场景。后续章节介绍评测结果。'
    zh_p2 = '开发者可以更低延迟部署该模型，并获得更精准的视觉定位表现。'
    mapping = {
        'GLM-5V-Turbo': 'GLM-5V-Turbo',
        source_blocks[0]['text']: zh_p1,
        source_blocks[1]['text']: zh_p2,
    }

    assert apply_translation([item], (lambda texts, *_: [mapping[t] for t in texts], 'test'), tmp_path) == 1
    push = public_item(item)
    site = site_item(item)
    assert push is not None and site is not None
    assert site['title'].startswith('GLM-5V-Turbo · ')
    assert push['translation']['title'] == site['title']
    assert public_text(site['title']) is True


def test_b3_positive_translated_chinese_title_not_double_composed(tmp_path):
    source_blocks = [
        {'type': 'p', 'text': 'We introduce Kimi K2 for coding tasks.'},
    ]
    item = _article_item(
        'kimi-blog', 'tools', 84732,
        title='Kimi K2',
        summary='Open agentic model.',
        blocks=source_blocks,
    )
    mapping = {
        'Kimi K2': 'Kimi K2 开源大模型发布',
        'Open agentic model.': '开源智能体大模型。',
        source_blocks[0]['text']: '我们发布面向编程任务的 Kimi K2 开源大模型。',
    }
    assert apply_translation([item], (lambda texts, *_: [mapping[t] for t in texts], 'test'), tmp_path) == 1
    site = site_item(item)
    push = public_item(item)
    assert site['title'] == 'Kimi K2 开源大模型发布'
    assert push['translation']['title'] == 'Kimi K2 开源大模型发布'


def test_b3_positive_long_chinese_summary_truncates_cleanly():
    long_summary = '这是一个非常长的中文摘要句子，包含大量关于分布式推理优化、显存管理策略以及多节点调度架构的详细技术描述与性能对比数据'
    composed = compose_proper_web_title('Kimi K2', summary=long_summary)
    assert composed.startswith('Kimi K2 · ')
    assert len(composed) <= len('Kimi K2 · ') + 50
    assert public_text(composed) is True


@pytest.mark.parametrize('bad_title', [
    'Breaking News Today',
    'Stocks Fall Sharply',
    'Elon Musk Fired',
    'Market Update',
    'Big News',
    'War In Ukraine',
    'OpenAI Launches New Agent',
    'OpenAI Launches New Model',
    'How we built an agent',
    'OpenAI Announces Major New Frontier Model',
    'Alpha Beta Gamma Delta Epsilon Zeta',
])
def test_b3_negative_english_sentence_and_six_word_titles_still_blocked(tmp_path, bad_title):
    assert is_proper_title_echo(bad_title, bad_title) is False
    source_blocks = [
        {'type': 'p', 'text': 'Details of the announcement are covered below.'},
    ]
    item = _article_item(
        'kimi-blog', 'tools', 84740,
        title=bad_title,
        summary='Short announcement summary.',
        blocks=source_blocks,
    )
    zh_summary = '本次发布带来了全新的模型更新。'
    zh_body = '下文详细介绍了本次发布的核心特性与工程评测结果。'
    mapping = {
        bad_title: bad_title,  # Failed translation echoing English headline!
        item['summary']: zh_summary,
        source_blocks[0]['text']: zh_body,
    }
    seen_kinds = []

    def fake_tr(texts, _lang, kinds=None):
        seen_kinds.extend(kinds or [])
        return [mapping[t] for t in texts]

    # 1) apply_translation rejects the echoed English headline and does NOT enqueue body.
    assert apply_translation([item], (fake_tr, 'test'), tmp_path) == 0
    assert 'web:block' not in seen_kinds
    assert item['translated'] is False

    # 2) Even if forcibly injected into item['translation'], BOTH public_item and site_item reject it!
    injected = deepcopy(item)
    zh_blocks = [{'type': 'p', 'text': zh_body}]
    injected['translated'] = True
    injected['translation'] = {
        'title': bad_title,
        'summary': zh_summary,
        'summary_source': item['summary'],
        'body': zh_body,
        'blocks': zh_blocks,
        'blocks_source': article_blocks_binding(item, zh_blocks),
        'engine': 'test',
        'label': '机器翻译',
    }
    assert public_item(injected) is None
    assert site_item(injected) is None


def test_b3_negative_kimi_echo_without_chinese_summary_or_body_never_leaks():
    source_blocks = [
        {'type': 'p', 'text': 'We introduce Kimi K2 today.'},
    ]
    item = _article_item(
        'kimi-blog', 'tools', 84750,
        title='Kimi K2',
        summary='',
        blocks=source_blocks,
    )
    item['translated'] = True
    item['translation'] = {
        'title': 'Kimi K2',
        'summary': '',
        'body_pending': True,
        'engine': 'test',
        'label': '机器翻译',
    }
    assert public_item(item) is None
    assert site_item(item) is None

    # Different English string (not an echo of orig_title) must also be rejected!
    assert is_proper_title_echo('Kimi K2', 'Different Brand') is False

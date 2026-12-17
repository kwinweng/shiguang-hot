"""Offline contract and red-team tests for item:692 Wave 2 PR-1.

Covers:
1. SYSTEM prompt incremental upgrade contract & tools/translate_deepseek.py wire regression.
2. Real production gate boundary lock (chinese_text / public_text / _usable_translation).
3. Synthetic A/B eval script 10-sample corpus & zero external file/DB access.
4. Official API domain lock & env/proxy override immunity.
5. Explicit HTTP redirect ban (301/302/303/307/308).
6. Zero automatic retry guarantee across HTTP/network/JSON/truncation failures.
7. Hard token (<=30,000) & CNY cost (<=¥2.0) caps + zero API secret leakage.
8. Forbidden production/repo output path rejection + --dry-run & fake-transport --run-live E2E.
"""
from __future__ import annotations

import ast
import email.message
import io
import json
import urllib.error
import urllib.request
import urllib.response
from pathlib import Path

import pytest

from rebang.bloggers.subscriptions import _usable_translation
from rebang.chinese_news import chinese_text, public_text
from rebang.translate.request_state import request_key
from tools import eval_translate_prompt_ab as ab
from tools import translate_deepseek as runner


# ---------------------------------------------------------------------------
# 1. SYSTEM prompt contract & tools/translate_deepseek.py wire regression
# ---------------------------------------------------------------------------

def test_system_prompt_incremental_contract_and_wire_protocol(monkeypatch):
    assert runner.MODEL == 'deepseek-flash'
    assert ab.NEW_SYSTEM == runner.SYSTEM
    assert ab.NEW_SYSTEM != ab.OLD_SYSTEM

    # Baseline OLD_SYSTEM must preserve exact historical 5-rule opening.
    assert ab.OLD_SYSTEM.startswith('你是专业的英译中新闻编辑。')
    assert '1. 忠实、通顺、自然，不增删内容，不加评论或解释，不总结。' in ab.OLD_SYSTEM

    # Upgraded SYSTEM must keep the 5-rule skeleton and add every required incremental rule.
    for required_fragment in (
        '每个键独立翻译',
        '绝不跨键合并',
        '键一个不少',
        '1. ',
        '2. ',
        '3. ',
        '4. ',
        '5. ',
        '消除英文长难句倒装与机械直译',
        '只在同段内拆成自然流畅的中文短句',
        '直接意译，不附英文原句',
        '新闻与文章用自然流畅的中文书面语',
        '评论、引语、短帖保留原有口吻与语气',
        '有通行中文名优先用中文名',
        '不得强行截断或篡改专有名词',
        '确需括注英文时最多 2 词',
        '绝不输出纯英文行',
        '绝不增、删或合并原有换行符',
    ):
        assert required_fragment in runner.SYSTEM, f'missing prompt contract clause: {required_fragment}'

    # Wire protocol regression: 1 system + 1 user, JSON object payload, model=deepseek-flash.
    captured = []

    def fake_open(req, timeout):
        captured.append((req, timeout))
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': 'stop', 'message': {'content': '{"1":"一","2":"二"}'}}],
            'usage': {'prompt_tokens': 20, 'completion_tokens': 6},
        }).encode('utf-8'))

    monkeypatch.setattr(runner.OPENER, 'open', fake_open)
    client = runner.DeepSeek('https://api.deepseek.com/chat/completions', 'deepseek-flash', 'test-key', 'none', 30)
    translations, usage = client.call(['First item', 'Second item'])
    assert translations == ['一', '二']
    assert usage == {'prompt_tokens': 20, 'completion_tokens': 6}
    assert len(captured) == 1
    body = json.loads(captured[0][0].data.decode('utf-8'))
    assert body['model'] == 'deepseek-flash'
    assert body['response_format'] == {'type': 'json_object'}
    assert len(body['messages']) == 2
    assert [m['role'] for m in body['messages']] == ['system', 'user']
    assert body['messages'][0]['content'] == runner.SYSTEM
    assert json.loads(body['messages'][1]['content']) == {'1': 'First item', '2': 'Second item'}

    # Cache/request key must NOT depend on SYSTEM prompt text.
    k1 = runner.row_request_key({'src': 'Hello world', 'src_lang': 'en'})
    assert k1 == request_key('Hello world', 'en', 'zh')


# ---------------------------------------------------------------------------
# 2. Real production gate boundary lock (chinese_text / public_text / _usable_translation)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ('source', 'candidate'),
    [
        ('OpenAI launches GPT-5 API with stronger Agent capabilities.', 'OpenAI 发布 GPT-5 API，Agent 能力大增。'),
        ('NVIDIA H200 GPU supply improves.', 'NVIDIA H200 GPU 供货改善。'),
        ('Vibe coding is rising fast among developers.', '氛围编程（vibe coding）在开发者中迅速兴起。'),
    ],
)
def test_real_gates_accept_one_to_two_word_tech_terms(source, candidate):
    assert chinese_text(candidate) is True
    assert public_text(candidate) is True
    assert _usable_translation(source, candidate) is True


@pytest.mark.parametrize(
    ('source', 'candidate'),
    [
        ('Microsoft Visual Studio Code ships new feature.', '微软 Visual Studio Code 上线新功能。'),
        ('Apple Vision Pro gets a price cut.', '苹果 Apple Vision Pro 降价。'),
        ('Use Model Context Protocol to connect tools.', '使用 Model Context Protocol 连接工具。'),
        ('Google Cloud Next announces new GPU.', 'Google Cloud Next 大会公布新 GPU。'),
    ],
)
def test_real_gates_lock_known_three_word_proper_noun_boundary(source, candidate):
    """Lock current production behavior: PR-1 does NOT relax chinese_text 3-word proper noun gate."""
    assert chinese_text(candidate) is False
    assert public_text(candidate) is True
    assert _usable_translation(source, candidate) is False


def test_real_gates_idiom_gloss_vs_clean_and_pure_english_line_and_preview_blog():
    src_idiom = 'The mother of all deals fell through.'
    bad_gloss = '“协议之母”（the mother of all deals）落空。'
    good_idiom = '这笔史无前例的重磅交易最终落空。'
    assert chinese_text(bad_gloss) is False
    assert public_text(bad_gloss) is False
    assert _usable_translation(src_idiom, bad_gloss) is False
    assert chinese_text(good_idiom) is True
    assert public_text(good_idiom) is True
    assert _usable_translation(src_idiom, good_idiom) is True

    pure_en_line = '第一行已完成中文翻译。\nThis second line remained in English.'
    assert chinese_text(pure_en_line) is False
    assert public_text(pure_en_line) is False
    assert _usable_translation('Line one.\nThis second line remained in English.', pure_en_line) is False

    # Preview blog boundary lock: colon splits "Claude Code" into a 2-word non-Han clause.
    preview_src = 'Claude Code: Getting Started Guide'
    preview_zh = 'Claude Code：新手上路指南'
    assert chinese_text(preview_zh) is True
    assert public_text(preview_zh) is True
    assert _usable_translation(preview_src, preview_zh) is False


# ---------------------------------------------------------------------------
# 3. Synthetic 10-sample corpus completeness & zero external file/DB access
# ---------------------------------------------------------------------------

def test_synthetic_corpus_covers_five_genres_and_has_zero_db_or_file_reads(monkeypatch):
    counts = ab.validate_samples(ab.SYNTHETIC_SAMPLES)
    assert len(ab.SYNTHETIC_SAMPLES) == 10
    assert counts == {'title': 2, 'summary': 2, 'long_body': 2, 'body_block': 2, 'comment': 2}

    long_bodies = [s for s in ab.SYNTHETIC_SAMPLES if s.genre == 'long_body']
    assert all('\n\n' in s.text for s in long_bodies)
    assert any('\n- ' in s.text for s in long_bodies)

    # Static AST audit: eval script must never import sqlite3 or production cache/store modules.
    script_path = Path(ab.__file__).resolve()
    tree = ast.parse(script_path.read_text(encoding='utf-8'), filename=str(script_path))
    imported_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ''
            imported_names.add(mod)
            imported_names.update(f'{mod}.{alias.name}' for alias in node.names)
    for forbidden in ('sqlite3', 'rebang.translate.request_state', 'rebang.translate.Cache', 'rebang.translate.list_pending'):
        assert forbidden not in imported_names

    # Runtime audit: dry-run must perform zero file opens and zero network opens.
    def forbid_open(*args, **kwargs):
        raise AssertionError('unexpected file or network open during dry-run')

    monkeypatch.setattr(urllib.request.OpenerDirector, 'open', forbid_open)
    monkeypatch.setattr(Path, 'read_text', forbid_open)
    monkeypatch.setattr(Path, 'read_bytes', forbid_open)
    summary = ab.run_dry_run()
    assert summary['network_calls'] == 0
    assert summary['sample_count'] == 10


# ---------------------------------------------------------------------------
# 4. Official API domain lock & env/proxy override immunity
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    'bad_url',
    [
        'http://api.deepseek.com/chat/completions',
        'https://evil.example/chat/completions',
        'https://api.deepseek.com.evil.com/chat/completions',
        'https://user@api.deepseek.com/chat/completions',
        'https://user:pass@api.deepseek.com/chat/completions',
        'https://api.deepseek.com:8443/chat/completions',
        'https://api.deepseek.com/v1/other',
        'https://api.deepseek.com/chat/completions?redirect=https://evil.example',
        'https://api.deepseek.com/chat/completions#frag',
        'https://API.DEEPSEEK.COM/chat/completions',
        ' https://api.deepseek.com/chat/completions ',
        'file:///etc/passwd',
    ],
)
def test_official_api_url_lock_rejects_every_nonofficial_url(bad_url):
    with pytest.raises(ab.SecurityViolationError):
        ab.validate_official_api_url(bad_url)

    budget = ab.BudgetTracker()
    called = []

    class BoomOpener:
        def open(self, req, timeout=None):
            called.append(req)
            raise AssertionError('opener must never be called for invalid URL')

    with pytest.raises(ab.SecurityViolationError):
        ab.call_deepseek_once(
            'old', ab.OLD_SYSTEM, ab.SYNTHETIC_SAMPLES,
            api_key='sk-redteam-secret-1234567890', budget=budget,
            opener=BoomOpener(), api_url=bad_url,
        )
    assert called == []


def test_env_overrides_and_proxies_are_strictly_ignored(monkeypatch, tmp_path):
    monkeypatch.setenv('DEEPSEEK_BASE_URL', 'https://evil.example/chat/completions')
    monkeypatch.setenv('REBANG_TRANSLATE_URL', 'http://evil.example/chat/completions')
    monkeypatch.setenv('OPENAI_BASE_URL', 'https://evil.example/v1')
    monkeypatch.setenv('REBANG_TRANSLATE_MODEL', 'other-model')
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('ALL_PROXY', 'http://127.0.0.1:9')

    opener = ab.build_safe_opener()
    assert not any(isinstance(h, urllib.request.ProxyHandler) for h in opener.handlers)
    assert not any(isinstance(h, (urllib.request.HTTPHandler, urllib.request.FileHandler, urllib.request.FTPHandler))
                   for h in opener.handlers)
    assert any(isinstance(h, urllib.request.HTTPSHandler) for h in opener.handlers)
    assert any(isinstance(h, ab.ForbiddenRedirectHandler) for h in opener.handlers)

    dry = ab.run_dry_run()
    assert dry['api_url'] == 'https://api.deepseek.com/chat/completions'
    assert dry['model'] == 'deepseek-flash'

    # Model lock rejects non-flash without echoing secret-like value.
    with pytest.raises(ab.SecurityViolationError) as exc_info:
        ab.validate_model('sk-accidentally-pasted-key')
    assert 'sk-accidentally-pasted-key' not in str(exc_info.value)

    # CLI exposes no --url / --model override flags.
    with pytest.raises(SystemExit) as stopped:
        ab.main(['--dry-run', '--url', 'https://evil.example/chat/completions'])
    assert stopped.value.code == 2


# ---------------------------------------------------------------------------
# 5. Explicit HTTP redirect ban (301/302/303/307/308)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('code', [301, 302, 303, 307, 308])
def test_http_redirects_are_immediately_rejected_and_never_followed(code):
    handler = ab.ForbiddenRedirectHandler()
    req = urllib.request.Request(ab.OFFICIAL_API_URL, method='POST')
    with pytest.raises(ab.RedirectForbiddenError):
        handler.redirect_request(req, None, code, 'Redirect', {}, 'https://evil.example/steal')

    # Full OpenerDirector integration: fake HTTPSHandler emits 30x -> ForbiddenRedirectHandler blocks it.
    attempts = []

    class RedirectingHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, request):
            attempts.append(request.full_url)
            headers = email.message.Message()
            headers['Location'] = 'https://evil.example/exfil'
            resp = urllib.response.addinfourl(io.BytesIO(b''), headers, request.full_url, code)
            resp.msg = 'Redirect'
            return resp

    opener = urllib.request.OpenerDirector()
    opener.add_handler(RedirectingHTTPSHandler())
    opener.add_handler(ab.ForbiddenRedirectHandler())
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    opener.add_handler(urllib.request.HTTPErrorProcessor())

    budget = ab.BudgetTracker()
    with pytest.raises(ab.RedirectForbiddenError):
        ab.call_deepseek_once(
            'old', ab.OLD_SYSTEM, ab.SYNTHETIC_SAMPLES,
            api_key='sk-redteam-secret-1234567890', budget=budget, opener=opener,
        )
    assert attempts == [ab.OFFICIAL_API_URL]


# ---------------------------------------------------------------------------
# 6. Zero automatic retry guarantee
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    'failure_kind',
    ['http_500', 'http_429', 'http_401', 'timeout', 'url_error', 'malformed_json', 'truncated_reply', 'invalid_reply'],
)
def test_zero_automatic_retries_on_any_failure(failure_kind):
    calls = []

    class FailingOpener:
        def open(self, req, timeout=None):
            calls.append(req.full_url)
            if failure_kind == 'http_500':
                raise urllib.error.HTTPError(req.full_url, 500, 'Internal Error', {}, io.BytesIO(b'err'))
            if failure_kind == 'http_429':
                raise urllib.error.HTTPError(req.full_url, 429, 'Rate Limited', {}, io.BytesIO(b'err'))
            if failure_kind == 'http_401':
                raise urllib.error.HTTPError(req.full_url, 401, 'Unauthorized', {}, io.BytesIO(b'err'))
            if failure_kind == 'timeout':
                raise TimeoutError('timed out')
            if failure_kind == 'url_error':
                raise urllib.error.URLError('connection reset')
            if failure_kind == 'malformed_json':
                return io.BytesIO(b'not-json{{{')
            if failure_kind == 'truncated_reply':
                return io.BytesIO(json.dumps({
                    'choices': [{'finish_reason': 'length', 'message': {'content': '{"1":"只有一半'}}],
                    'usage': {'prompt_tokens': 100, 'completion_tokens': 50},
                }).encode('utf-8'))
            return io.BytesIO(json.dumps({
                'choices': [{'finish_reason': 'stop', 'message': {'content': 'plain text not json'}}],
                'usage': {'prompt_tokens': 100, 'completion_tokens': 50},
            }).encode('utf-8'))

    budget = ab.BudgetTracker()
    with pytest.raises(ab.LiveEvalError):
        ab.call_deepseek_once(
            'old', ab.OLD_SYSTEM, ab.SYNTHETIC_SAMPLES,
            api_key='sk-redteam-secret-1234567890', budget=budget, opener=FailingOpener(),
        )
    assert len(calls) == 1
    assert ab.MAX_AUTO_RETRIES == 0


# ---------------------------------------------------------------------------
# 7. Hard token / CNY cost caps & zero secret leakage red-team
# ---------------------------------------------------------------------------

def _valid_batch_payload(prefix: str, *, bad_idiom_for_3: bool = False) -> dict[str, str]:
    return {
        '1': f'{prefix}OpenAI 发布 GPT-5 API，芯片厂商竞相将延迟再降 40%。',
        '2': f'{prefix}一味唱衰氛围编程（vibe coding），会错过 GitHub 2026 年开发者激增背后的真正变化。',
        '3': (
            '两家欧洲云服务商耗时 18 个月谈判这笔被称为“协议之母”（the mother of all deals）的交易，最终放弃了 42 亿美元合并案。'
            if bad_idiom_for_3 else
            f'{prefix}历经 18 个月谈判后，两家欧洲云服务商还是放弃了这笔 42 亿美元的重磅合并案；此前监管机构警告，将 NVIDIA H200 算力与排他协议捆绑会挤压中小对手。'
        ),
        '4': f'{prefix}许多企业管理者寄望于灵丹妙药，匆忙在旧代码库中铺开 Claude Code；但一项覆盖 1,200 支工程团队的基准测试显示，只有先打通代码评审瓶颈，效率才会真正提升。',
        '5': (
            f'{prefix}近十年来，市政电力公司一直把电网储能当成可有可无的配角，每逢夏季用电高峰压得老旧变电站吃紧，就一拖再拖。2025 年这一盘算彻底改写，美国中西部三州的数据中心运营商签下了总计 6.8 吉瓦的 15 年期购电协议。\n\n'
            '“我们不再按每年 2% 的平稳负荷增长来做规划了，”Plains Power 首席工程师 Elena Morales 表示，2029 年前储能电池装机量必须翻三倍，才能把区域备用容量维持在 14% 以上。'
        ),
        '6': (
            f'{prefix}开源权重模型很少能在不烧掉九位数训练预算的情况下，如此迅速地缩小与前沿 API 的差距。借助更精细的数据筛选与稀疏路由，使用 Python 和 DeepSeek 工具链的小团队几周内就能交付垂直助手，而不再耗时数个季度。\n\n'
            '不过，延迟只说明了一半问题：\n'
            '- 80GB 加速卡上的真正瓶颈依然是显存带宽。\n'
            '- 连续执行 12 步 Agent 调用后，工具调用的可靠性仍会大幅下滑。'
        ),
        '7': f'{prefix}直到周二季度财报公布，分析师们才不得不正视眼前的核心矛盾：尽管 AI 推理业务带动营收创下 31% 的新高，但三大超大规模云厂商的资本开支飙升至 640 亿美元，自由现金流跌至 2019 年以来最低水平。',
        '8': f'{prefix}v2.4 版本专为没雇专职 DevOps 的小团队打造，开箱即可上手，在保持完整 SQLite 兼容的同时，把冷启动耗时从 950 毫秒压缩到 180 毫秒。',
        '9': f'{prefix}说实话，我真看腻了动不动就把每个新 Agent 框架吹成神器的说法。我们熬夜折腾了三周迁移流水线，结果发现一段 60 行的 Python 脚本跑得更快，人也省心多了。',
        '10': f'{prefix}刷到那些号称提效十倍的评测长帖，听听就好——“在我演示仓库里能跑通”，跟扛住周一早高峰 50,000 名真实用户流量完全是两码事。',
    }


def test_budget_hard_caps_cannot_be_raised_and_abort_on_token_or_cost_overrun(tmp_path):
    with pytest.raises(ab.SecurityViolationError):
        ab.validate_budget_caps(30_001, 2.0)
    with pytest.raises(ab.SecurityViolationError):
        ab.validate_budget_caps(30_000, 2.01)

    # Pre-request cap prevents any HTTP call when remaining budget is below worst-case request.
    calls = []

    class CountingOpener:
        def __init__(self, usage):
            self.usage = usage

        def open(self, req, timeout=None):
            calls.append(req.full_url)
            return io.BytesIO(json.dumps({
                'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(_valid_batch_payload(''), ensure_ascii=False)}}],
                'usage': self.usage,
            }).encode('utf-8'))

    with pytest.raises(ab.BudgetExceededError):
        ab.run_live_eval(
            tmp_path / 'too-tight-tokens.json',
            api_key='sk-redteam-secret-1234567890',
            opener=CountingOpener({'prompt_tokens': 10, 'completion_tokens': 10}),
            max_total_tokens=1000,
        )
    assert calls == []

    with pytest.raises(ab.BudgetExceededError):
        ab.run_live_eval(
            tmp_path / 'too-tight-cost.json',
            api_key='sk-redteam-secret-1234567890',
            opener=CountingOpener({'prompt_tokens': 10, 'completion_tokens': 10}),
            max_total_cost_cny=0.01,
        )
    assert calls == []

    # Post-request token cap: request 1 reports >30,000 tokens -> immediately aborts before request 2!
    calls.clear()
    with pytest.raises(ab.BudgetExceededError):
        ab.run_live_eval(
            tmp_path / 'over-30k.json',
            api_key='sk-redteam-secret-1234567890',
            opener=CountingOpener({'prompt_tokens': 18_000, 'completion_tokens': 12_500}),
        )
    assert len(calls) == 1
    assert not (tmp_path / 'over-30k.json').exists()

    # Post-request cost cap: request 1 cost exceeds ¥0.20 cap even while under 30,000 tokens -> aborts!
    calls.clear()
    with pytest.raises(ab.BudgetExceededError):
        ab.run_live_eval(
            tmp_path / 'over-cost.json',
            api_key='sk-redteam-secret-1234567890',
            opener=CountingOpener({'prompt_tokens': 5_000, 'completion_tokens': 15_000}),
            max_total_tokens=25_000,
            max_total_cost_cny=0.20,
        )
    assert len(calls) == 1
    assert not (tmp_path / 'over-cost.json').exists()


def test_zero_secret_leakage_across_normal_and_error_paths(tmp_path, monkeypatch, capsys):
    fake_secret = 'sk-redteam-secret-1234567890'
    monkeypatch.setenv('DEEPSEEK_API_KEY', fake_secret)

    # 1) Transport error embedding the fake secret must never leak to stderr/stdout.
    class LeakyErrorOpener:
        def open(self, req, timeout=None):
            raise urllib.error.URLError(f'Authorization: Bearer {fake_secret}')

    monkeypatch.setattr(ab, 'build_safe_opener', lambda: LeakyErrorOpener())
    rc = ab.main(['--run-live', '--out', str(tmp_path / 'err.json'), '--seed', '7'])
    captured = capsys.readouterr()
    assert rc == 1
    assert fake_secret not in captured.out
    assert fake_secret not in captured.err
    assert not (tmp_path / 'err.json').exists()

    # 2) Malicious API response echoing secret in translation content must be blocked before write.
    class EchoSecretOpener:
        def open(self, req, timeout=None):
            data = _valid_batch_payload('')
            data['1'] = f'含泄漏密钥 {fake_secret} 的译文'
            return io.BytesIO(json.dumps({
                'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(data, ensure_ascii=False)}}],
                'usage': {'prompt_tokens': 1000, 'completion_tokens': 600},
            }).encode('utf-8'))

    monkeypatch.setattr(ab, 'build_safe_opener', lambda: EchoSecretOpener())
    rc = ab.main(['--run-live', '--out', str(tmp_path / 'echo.json'), '--seed', '7'])
    captured = capsys.readouterr()
    assert rc == 2
    assert fake_secret not in captured.out
    assert fake_secret not in captured.err
    assert not (tmp_path / 'echo.json').exists()
    assert not (tmp_path / 'echo.blind.md').exists()

    # 3) Normal run via CLI: zero secret in stdout, stderr, JSON report, and blind markdown.
    class CleanOpener:
        def open(self, req, timeout=None):
            return io.BytesIO(json.dumps({
                'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(_valid_batch_payload(''), ensure_ascii=False)}}],
                'usage': {'prompt_tokens': 1200, 'completion_tokens': 800},
            }).encode('utf-8'))

    monkeypatch.setattr(ab, 'build_safe_opener', lambda: CleanOpener())
    out_file = tmp_path / 'clean-report.json'
    rc = ab.main(['--run-live', '--out', str(out_file), '--seed', '7'])
    captured = capsys.readouterr()
    assert rc == 0
    assert fake_secret not in captured.out
    assert fake_secret not in captured.err
    assert fake_secret not in out_file.read_text(encoding='utf-8')
    assert fake_secret not in (tmp_path / 'clean-report.blind.md').read_text(encoding='utf-8')


# ---------------------------------------------------------------------------
# 8. Forbidden output paths + --dry-run & fake-transport --run-live E2E
# ---------------------------------------------------------------------------

def test_forbidden_output_paths_rejected_before_network(tmp_path):
    symlink_target = tmp_path / 'tg.db'
    symlink_path = tmp_path / 'sneaky-link.json'
    symlink_path.symlink_to(symlink_target)

    bad_paths = [
        tmp_path / 'tg.db',
        tmp_path / 'cache.json',
        tmp_path / 'translations.json',
        tmp_path / 'requests.sqlite3',
        tmp_path / 'pending.json',
        tmp_path / '.git' / 'out.json',
        tmp_path / 'var' / 'out.json',
        tmp_path / 'var' / 'rebang' / 'out.json',
        ab.REPO_ROOT / 'out.json',
        ab.REPO_ROOT / 'var' / 'rebang' / 'eval.json',
        Path('var/eval.json'),
        symlink_path,
    ]
    called = []

    class NeverOpener:
        def open(self, req, timeout=None):
            called.append(req)
            raise AssertionError('network must never be called for forbidden output path')

    for bad in bad_paths:
        with pytest.raises(ab.SecurityViolationError):
            ab.run_live_eval(
                bad,
                api_key='sk-redteam-secret-1234567890',
                opener=NeverOpener(),
            )
    assert called == []


def test_dry_run_cli_offline_without_api_key(monkeypatch, capsys):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.setattr(
        urllib.request.OpenerDirector,
        'open',
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('dry-run must not open network')),
    )
    rc = ab.main(['--dry-run'])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['mode'] == 'dry-run'
    assert payload['network_calls'] == 0
    assert payload['api_url'] == 'https://api.deepseek.com/chat/completions'
    assert payload['model'] == 'deepseek-flash'
    assert payload['max_auto_retries'] == 0
    assert payload['redirect_forbidden'] is True
    assert payload['sample_count'] == 10
    assert payload['budget_worst_case']['worst_case_total_tokens'] <= 30_000
    assert payload['budget_worst_case']['worst_case_cost_cny'] <= 2.0


def test_run_live_end_to_end_with_fake_transport_metrics_and_blind_shuffle(tmp_path):
    seen_requests = []

    class FakeABOpener:
        def open(self, req, timeout=None):
            body = json.loads(req.data.decode('utf-8'))
            seen_requests.append((req.full_url, req.get_header('Authorization'), body))
            is_old = body['messages'][0]['content'] == ab.OLD_SYSTEM
            translations = _valid_batch_payload('旧版：' if is_old else '新版：', bad_idiom_for_3=is_old)
            return io.BytesIO(json.dumps({
                'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(translations, ensure_ascii=False)}}],
                'usage': {'prompt_tokens': 1300 if is_old else 1500, 'completion_tokens': 900 if is_old else 950},
            }).encode('utf-8'))

    out_path = tmp_path / 'eval-692-ab.json'
    summary = ab.run_live_eval(
        out_path,
        seed=42,
        api_key='sk-redteam-secret-1234567890',
        opener=FakeABOpener(),
    )

    assert len(seen_requests) == 2
    assert all(url == 'https://api.deepseek.com/chat/completions' for url, _, _ in seen_requests)
    assert all(auth == 'Bearer sk-redteam-secret-1234567890' for _, auth, _ in seen_requests)
    assert seen_requests[0][2]['messages'][0]['content'] == ab.OLD_SYSTEM
    assert seen_requests[1][2]['messages'][0]['content'] == ab.NEW_SYSTEM
    assert all(b['model'] == 'deepseek-flash' for _, _, b in seen_requests)
    assert all(sorted(json.loads(b['messages'][1]['content']).keys(), key=int) == [str(i) for i in range(1, 11)]
               for _, _, b in seen_requests)

    assert summary['budget']['requests_sent'] == 2
    assert summary['budget']['total_tokens'] == 4650
    assert summary['budget']['estimated_cost_cny'] < 2.0
    assert summary['old_metrics']['json_complete_rate'] == 1.0
    assert summary['new_metrics']['json_complete_rate'] == 1.0
    assert summary['old_metrics']['all_gates_passed'] == 9
    assert summary['new_metrics']['all_gates_passed'] == 10
    assert summary['new_metrics']['newline_preserved_count'] == 10

    report = json.loads(out_path.read_text(encoding='utf-8'))
    blind_md = (tmp_path / 'eval-692-ab.blind.md').read_text(encoding='utf-8')
    assert len(report['blind_items']) == 10
    assert set(report['blind_key'].keys()) == {str(i) for i in range(1, 11)}
    # Shuffle with seed=42 must mix A/B assignments (not all identical).
    a_labels = {report['blind_key'][str(i)]['A'] for i in range(1, 11)}
    assert a_labels == {'old', 'new'}
    # Blind sheet must contain all 10 samples and zero old/new key markers.
    assert '## 样本 1（体裁：title）' in blind_md
    assert '## 样本 10（体裁：comment）' in blind_md
    assert 'blind_key' not in blind_md
    assert 'OLD_SYSTEM' not in blind_md
    assert 'NEW_SYSTEM' not in blind_md

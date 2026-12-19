"""Tests for item:840 PR-W2c: unified text_gate_state for Weibo Chinese quote cards."""
from datetime import datetime, timezone

import pytest

from rebang.bloggers.common import comment_translation_input, quote_translation_input, translate_quote
from rebang.chinese_news import public_text, site_item, text_gate_state
from rebang.translate import Cache, Translator

NOW = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)


def _weibo_quote_item(item_id, body, quote_text, *, kind=None, handle='1421019895', display_name='测试原博主'):
    quote = {
        'handle': handle,
        'display_name': display_name,
        'text': quote_text,
        'url': f'https://weibo.com/{handle}/SyntheticQuote',
        'published_at': NOW.isoformat(),
    }
    if kind:
        quote['kind'] = kind
    return {
        'id': item_id,
        'kind': 'post',
        'channel': None,
        'source_id': 'weibo-1233486457',
        'source_name': '微博博主',
        'title': '',
        'summary': body,
        'body': body,
        'url': 'https://weibo.com/1233486457/SyntheticPost',
        'image': None,
        'published_at': NOW.isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'blogger': {
            'platform': 'weibo',
            'handle': '1233486457',
            'display_name': '微博博主',
            'media': [],
            'quote': quote,
        },
    }


@pytest.mark.parametrize('sample', [
    '',
    '   ',
    '👍',
    '2026-12-14',
    'https://weibo.com/1421019895/RvVHybTyj',
    '🔥 100% https://example.com/b',
    '@OpenAI',
    '@karminski',
    '@elonmusk @sama',
    '@zhang_kk.ai',
    '#AI#',
    '#LLM#',
    '#LocalLLaMA#',
    '#DeepSeek#',
    '#deepseek-v4.1-flash-1214#',
    '#AI##LocalLLaMA##deepseek-v4.1-flash-1214#',
    '#GPT-6.3#',
    '#GPT-6.3 Astra#',
    '#DeepSeek V4.1 Flash#',
    'ID: RvWQRkX1L',
    'UID: 1421019895',
    'RvWQRkX1L',
    'A100',
    '128GB',
    '48kHz',
    'v0.2.30',
    'DeepSeek-V4.1-Flash-1214',
    'Qwen3-235B-A22B',
    'Qwen4-35B-A3B',
    'GPT-6.3 Astra',
    'M4 Max',
    'iPhone 17 Pro',
    'iPhone 17 Pro Max',
    'MacBook Pro',
    'CUDA 12.9',
    'OpenAI',
    'DeepSeek',
    'ChatGPT',
    'GitHub',
    'LocalLLaMA',
    'OpenAI, DeepSeek, GitHub',
    'MP3 / AAC / FLAC / WAV',
    'GPT-6.3 Astra, Qwen3-235B-A22B',
    'via @OpenAI',
    'via cnBeta.COM',
    'via OpenAI',
    'by @karminski',
    'uv run pytest',
    'pip install -U vllm',
    'git status',
    'docker compose up -d',
    'export CUDA_VISIBLE_DEVICES=0',
    '```python\ndef foo():\n    return 1\n```',
    'GPT-6.3 Astra\nhttps://weibo.com/1421019895/RvVHybTyj\n#AI#',
    'DeepSeek-V4.1-Flash-1214\n#LocalLLaMA#\nhttps://weibo.com/2169039837/RvWQRkX1L',
])
def test_text_gate_state_allows_non_prose_metadata_handles_tags_and_short_models(sample):
    assert text_gate_state(sample, strict=True) == 'no_translate'


@pytest.mark.parametrize('sample', [
    '这是一条中文原帖，含 Claude Code 2.0。',
    '请问怎么判断这是AI[求饶]',
    # 同构于线上样本 weibo-linfcstmr:5375986288823052 / 5376154229803784 / 5376146213441993（含 CLI 标志参数与双话题标签）
    '日常对话、长推理回答或超长上下文优先选 DFlash2 (--draft dflash2 --draft-tap block-input --draft-conf 0.35 --spec 6~8), 这样又快又省显存。\n#HOW I AI##deepseek-v4.1-flash-1214#',
    '实测参数：--draft dflash2 --spec 8 直接提速 20%。',
    # 同构于线上样本 weibo-1233486457:5376770653030112（硬件/内存规格 + 渲染场景）
    '用 MacBook Pro M4 Max 128GB unified memory 跑圆明园渲染，内存直接飙到 110GB。',
    '转发 @张抗抗KK @karminski-牙医 @zhang_kk.ai 的实测，#GPT-6.3 Astra# #AI for All# 太猛了。',
    '一行代码搞定：torch.compile(model, mode="reduce-overhead") 提速明显。',
    '看这个仓库 https://example.com/v2/some-long-english-slug-here 真不错。',
    '今天测试了 DeepSeek-V4.1-Flash-1214，KV Cache 压缩 + Computer Use 表现太顶了！',
])
def test_text_gate_state_allows_chinese_weibo_quotes_with_technical_tokens(sample):
    assert text_gate_state(sample, strict=True) == 'chinese'


@pytest.mark.parametrize('sample', [
    # === R1 B1 阻断回归：无汉字路径 Title Case 话题 / 普通英文词话题 / 多话题组合 ===
    '#Breaking News Today#',
    '#Just Shipped#',
    '#Big News#',
    '#Game Over#',
    '#Happy New Year#',
    '#Mind Blown#',
    '#Love It#',
    '#Breaking News Today# #Just Shipped#',
    '#Breaking#',
    '#Amazing#',
    '#News#',
    '#Update#',
    '#Hello#',
    '#Thanks#',
    '#Congratulations#',
    '#Breaking',
    '#News',
    '#Amazing',
    '#BIG#',
    '#NEW#',
    '#NEWS#',
    '#TRUE#',
    '#LOVE#',
    '#WINS#',
    '#EPIC#',
    '#MOM#',
    '#FED#',
    '#HOW I AI#',
    '#HOW I AI##deepseek-v4.1-flash-1214#',
    '#AI for All#',
    '#GPT-5 Launches#',
    '#OpenAI Wins#',
    '#iPhone Sucks#',
    '#AI# #Breaking News Today#',
    '#DeepSeek# #Big News#',
    '#2026 Preview#',
    # === R1 B1 阻断回归：品牌/型号 + 普通英文动词/形容词/名词（2 词、3 词及多行） ===
    'OpenAI Launches',
    'OpenAI Wins',
    'GPT-5 Launches',
    'GPT-5 Released',
    'iPhone Sucks',
    'GPT-5 Launches\nOpenAI Wins',
    'OpenAI Update',
    'DeepSeek News',
    'Apple Fails',
    'Claude Works',
    'GPT-5 Amazing',
    'MacBook Broken',
    'ChatGPT Down',
    'GitHub Outage',
    'CUDA Fast',
    'M4 Slow',
    'iPhone 17 Amazing',
    'GPT-6.3 Broken',
    '@OpenAI Launches',
    '@OpenAI Wins',
    '@OpenAI Pro',
    '2026-12-14\nGPT-5 Launches',
    # 孤立档位词 / 裸数字 + 档位词（无品牌或型号锚点）
    'Pro',
    'Max',
    'Ultra',
    'Flash',
    'Mini',
    'Plus',
    'Preview',
    'Pro Max',
    '2026 Preview',
    '100 Plus',
    '17 Pro',
    # 同类列表 / 署名 / 裸 CLI 伪装英文短句边界
    'OpenAI Launches, Google Wins',
    'GPT-5 Released, Apple Sucks',
    'iPhone 17, Totally Broken',
    'GPT-6.3, 2026 Preview',
    'via OpenAI Launches',
    'source: GPT-5 Released',
    'source: Breaking News',
    'via The New York Times',
    'docker launches new feature',
    'python wins benchmark',
    'cargo ships delayed',
    'brew tastes great',
    'curl hair tutorial',
    'node runs fast',
    'sh quiet please',
    'uv rays hurt skin',
    # 纯英文推文、问句、多段评论
    'We just shipped a new release today.',
    'We just shipped a new release today with 2x faster inference.',
    'This is actually insane, we need to test this right now.',
    'Are you CiCi？[doge]',
    'Are you CiCi?',
    'Please review the previous draft before shipping.',
    'First paragraph explains the new benchmark.\n\nSecond paragraph compares latency across three clusters.',
    # 短英文标题、感叹、普通列表、介词短语（严禁误判为 no_translate）
    'OpenAI Launches New Model',
    'OpenAI Launches Model 2.0',
    'Apple Releases iOS 26',
    'Apple Announces New iPhone',
    'This Changes Everything',
    'We Just Shipped It',
    'The Future of AI',
    'How to Build Agents',
    'Attention Is All You Need',
    'Big news',
    'Great point',
    'Good morning',
    'New release',
    'Coming soon',
    'Thank you',
    'Totally agree',
    'Makes sense',
    'Well said',
    'Breaking News',
    'Huge Update',
    'Amazing',
    'Agreed',
    'True',
    'Congratulations',
    'TRUE',
    'AMAZING',
    'BREAKING NEWS',
    'Fast, Cheap, Good',
    'Breaking, New Release',
    'by the way',
    'from a new blog post',
    'from the team',
    '404 Not Found',
    'COVID-19 is spreading fast across the region.',
    # 伪装成话题标签 / CLI / ID / 函数调用的英文句子
    '#We just shipped a new release.#',
    '#This is great#',
    '#Breaking news today#',
    '#Please review the draft#',
    '-- this is an English sentence after double dash',
    '--flag This is an untranslated English sentence.',
    'ID: hello world this is english',
    '中文正文，foo.bar(this is an untranslated English sentence) 结束。',
    # 非拉丁外文（日文假名 / 韩文 / 俄文）
    'こんにちは',
    '안녕하세요',
    'Привет мир',
    '#こんにちは#',
    # 中文夹杂未译英文句子/从句（含数字/模型名/handle/单位对抗绕过样本）
    '前排围观测试，顺便说一句。Please review the previous draft carefully.',
    '第一句中文。We just shipped a new release today.',
    '中文正文。We shipped v2 and it works great today.',
    '中文标题。Try again.',
    '中文正文（Coming soon.）',
    '中文正文（Stop!）',
    '中文正文（This is an untranslated English sentence inside brackets）继续中文。',
    '中文正文（This is an untranslated English sentence with 128GB RAM）继续中文。',
    '中文正文（--draft This is an untranslated English sentence）继续中文。',
    '中文正文 #We just shipped a new release today.# 结束。',
    '中文正文，this is insane，太强了',
    '中文正文，we just shipped，太快了',
    '中文正文。\nThis new local inference engine reduces memory footprint by 40%.',
    '中文正文。\nThis is a short sentence.',
    '中文正文。Are you CiCi？[doge]',
    '中文正文，we shipped dflash2 right now，太强了',
    '中文正文，please try dflash2 right now，太强了',
    '中文正文，OpenAI launched gpt4 today，太强了',
    '中文正文，Google released gemini3 for everyone，太强了',
    '中文正文（OpenAI launched gpt4 today）结束。',
    '中文正文。Check out @OpenAI #DeepSeek# v2.0 today',
    '中文正文。\nWe shipped dflash2 today',
    '中文正文。\nOpenAI launched gpt4 for all developers',
    # 多行混合：合法元数据行 + 未译英文行
    '@OpenAI\nWe just shipped a new release today.',
])
def test_text_gate_state_blocks_untranslated_english_and_foreign_prose(sample):
    assert text_gate_state(sample, strict=True) == 'translate'


def test_weibo_chinese_quotes_pass_without_translation_pending_and_stay_symmetric(tmp_path):
    """W2-5 对称性回归：3 类微博中文引用正样本不入翻译队列、不标 translation_pending，真英文引用 100% 拦截。"""
    cache = Cache(tmp_path / 'cache.json')
    tr = Translator('cache', cache)

    positive_quotes = [
        (
            'weibo-1233486457:5376770653030112',
            '我也在跑一个圆明园，深刻体会了什么叫算力即生产力。云端A100加本地Mac也是根本不够看。',
            '用 MacBook Pro M4 Max 128GB unified memory 跑 Blender 渲染，内存直接飙到 110GB。',
        ),
        (
            'weibo-linfcstmr:5376154229803784',
            '这是真.眩晕瘫坐了......',
            '优先选 DFlash2 (--draft dflash2 --draft-tap block-input --draft-conf 0.35 --spec 6~8), 跑分太猛了。\n#HOW I AI##deepseek-v4.1-flash-1214#',
        ),
        (
            'weibo-linfcstmr:5376146213441993',
            '马上会有一大堆国产flash模型要发布，deepseek这下估计都给干懵了......',
            'DeepSeek-V4.1-Flash-1214\n#LocalLLaMA#\nhttps://weibo.com/2169039837/RvWQRkX1L',
        ),
    ]

    for item_id, body, quote_text in positive_quotes:
        item = _weibo_quote_item(item_id, body, quote_text)
        assert quote_translation_input(item['blogger']['quote']) == (None, None)
        translate_quote(item, tr)
        pub = site_item(item)
        assert pub is not None
        pub_q = pub['blogger']['quote']
        assert pub_q.get('translation_pending') is not True
        assert pub_q['text'] == quote_text

    assert cache.pending == {}

    # 负样本 1：带评论的英文引用（含 B1 短标题/话题反例）→ 入队翻译 + 发布侧标 translation_pending 且不泄露原文
    for en_quote in (
        'We just shipped a new reasoning model with 2x lower latency across benchmarks.',
        'OpenAI Launches',
        'GPT-5 Released',
        '#Breaking News Today# #Just Shipped#',
    ):
        en_item = _weibo_quote_item('weibo-en:1', '这个模型更新值得关注。', en_quote)
        assert quote_translation_input(en_item['blogger']['quote']) == (en_quote, 'en')
        pub_en = site_item(en_item)
        assert pub_en is not None
        assert pub_en['blogger']['quote'].get('translation_pending') is True
        assert pub_en['blogger']['quote']['text'] == ''
        # 纯转发（无评论）→ 整条拦截，绝不漏发纯英文引用上架
        fwd_en_item = _weibo_quote_item('weibo-fwd-en:1', '', en_quote, kind='forward')
        assert site_item(fwd_en_item) is None

    # 负样本 2：中文夹杂未译英文句子的引用 → 入队 (mul) + 发布侧标 translation_pending
    mixed_quote = '前排围观测试，顺便说一句。Please review the previous draft carefully.'
    mixed_item = _weibo_quote_item('weibo-mix:1', '转发看看。', mixed_quote)
    assert quote_translation_input(mixed_item['blogger']['quote']) == (mixed_quote, 'mul')
    pub_mixed = site_item(mixed_item)
    assert pub_mixed is not None
    assert pub_mixed['blogger']['quote'].get('translation_pending') is True
    assert pub_mixed['blogger']['quote']['text'] == ''


def test_quote_dispatch_and_release_gate_strict_parity():
    """不变量检查：送译侧 quote_translation_input / comment_translation_input 与发布侧 site_item 共享唯一谓词。"""
    probe_texts = [
        '@karminski',
        '#AI##LocalLLaMA##deepseek-v4.1-flash-1214#',
        'GPT-6.3 Astra',
        'M4 Max',
        'Qwen3-235B-A22B',
        'ID: RvWQRkX1L',
        '优先选 DFlash2 (--draft dflash2 --spec 6~8), 提速明显。',
        '#Breaking News Today#',
        '#Just Shipped#',
        '#Breaking#',
        'OpenAI Launches',
        'GPT-5 Released',
        'iPhone Sucks',
        'GPT-5 Launches\nOpenAI Wins',
        'OpenAI Launches, Google Wins',
        'We just shipped a new release today.',
        'OpenAI Launches New Model',
        '中文正文。We shipped dflash2 today',
        '中文正文（OpenAI launched gpt4 today）结束。',
        'こんにちは',
    ]
    for txt in probe_texts:
        state = text_gate_state(txt, strict=True)
        q_in, _ = quote_translation_input({'handle': '1', 'text': txt})
        c_in, _ = comment_translation_input({'handle': '1', 'text': txt})
        pub = site_item(_weibo_quote_item('weibo-parity:1', '中文评论。', txt))
        assert pub is not None
        pending = pub['blogger']['quote'].get('translation_pending') is True
        needs_tr = state == 'translate'
        assert (q_in is not None) is needs_tr, txt
        assert (c_in is not None) is needs_tr, txt
        assert pending is needs_tr, txt
        if needs_tr:
            assert pub['blogger']['quote']['text'] == ''
        else:
            assert pub['blogger']['quote']['text'] == txt


def test_public_text_news_channel_baseline_unchanged():
    """确保新闻通道底线 public_text 未被放宽：无汉字文本仍 100% 返回 False。"""
    for non_han in (
        '@OpenAI',
        '#AI#',
        '#LocalLLaMA#',
        'GPT-6.3 Astra',
        'DeepSeek-V4.1-Flash-1214',
        'OpenAI, DeepSeek, GitHub',
        'uv run pytest',
        'via @OpenAI',
        'We just shipped a new release today.',
    ):
        assert public_text(non_han) is False, non_han

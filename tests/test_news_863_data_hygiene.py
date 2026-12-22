"""item:863 后端数据与健康状态止血：全量离线红队与回归单测。

覆盖四项修复（全部使用合成样本，不联网、不读 .env/Cookie/会话、不碰 tg.db）：
1. 公众号同账号规范化标题 + 24h 时间窗去重（WeChat2RSS __biz=... 与 WeRead MP_WXS_... 优先留 blocks，绝不误删）
2. 超长标题（>120 字，如 1,104 字正文灌入 title）提取首句/首行（≤80 字）并完整保留正文/blocks；短标题 ≤120 零变化
3. 推特外文引用防久卡 translation_pending（留存旧卡漏入队自愈、坏译文有界一次修复、超重试/超时输出诚实状态且公网零英文外露）
4. 微博 login_expired + RSSHub 近 24h 兜底健康文案诚实化（保留 login_expired 供 BI 巡检，消除矛盾的「停更于 MM-DD」）
"""
import copy
import itertools
import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import pytest

from rebang.bloggers import run as runmod
from rebang.bloggers import weread as weread_mod
from rebang.bloggers.common import (
    MAX_TITLE_CHARS,
    TITLE_EXTRACT_CHARS,
    dedupe_wechat_items,
    extract_short_title,
    normalize_overlong_title,
    quote_translation_input,
    translate_quote,
)
from rebang.bloggers.feed import feed_posts
from rebang.chinese_news import QUOTE_TRANSLATION_TIMEOUT, site_item
from rebang.contract.schema import load_bloggers, validate_item, validate_items_envelope
from rebang.site import builder as site_builder
from rebang.site.health import WEIBO_FALLBACK_REASON, build_health
from rebang.translate import Cache, Translator, text_key

NOW = datetime.fromisoformat('2026-12-20T12:00:00+08:00')


def _platform(pid):
    return next(p for p in load_bloggers()['platforms'] if p['id'] == pid)


def _account(pid, handle):
    return next(a for a in _platform(pid)['accounts'] if a['handle'] == handle)


def _wechat_post(
    native_id,
    *,
    handle='MacTalk',
    source_name='MacTalk（池建强）',
    display_name='MacTalk（池建强）',
    title='聊聊 AI 时代程序员的新工作流',
    body='完整正文内容。',
    url='https://mp.weixin.qq.com/s?__biz=MjM5ODQ2MDIyMA==&mid=1001&idx=1&sn=abc',
    published_at=None,
    fetched_at=None,
    blocks=None,
):
    sid = f'wechat-{handle}'
    item = {
        'id': f'{sid}:{native_id}',
        'kind': 'post',
        'channel': None,
        'source_id': sid,
        'source_name': source_name,
        'title': title,
        'summary': body[:200],
        'body': body,
        'url': url,
        'image': None,
        'published_at': (published_at or NOW).isoformat(),
        'fetched_at': (fetched_at or NOW).isoformat(),
        'lang': 'zh',
        'blogger': {
            'platform': 'wechat',
            'handle': handle,
            'display_name': display_name,
            'media': [],
            'quote': None,
        },
    }
    if blocks is not None:
        item['blocks'] = blocks
    return item


def _x_quoted_post(
    post_id='9000000000000000101',
    *,
    comment='这是一条中文博主评论：这个进展值得持续关注。',
    quote_text='We are scaling Starship production faster than ever before.',
    quote_kind=None,
    fetched_at=None,
    published_at=None,
    quote_extra=None,
):
    quote = {
        'handle': 'elonmusk',
        'display_name': 'Elon Musk',
        'text': quote_text,
        'url': 'https://x.com/elonmusk/status/9000000000000000001',
        'published_at': (published_at or (NOW - timedelta(hours=4))).isoformat(),
    }
    if quote_kind:
        quote['kind'] = quote_kind
    if quote_extra:
        quote.update(quote_extra)
    return {
        'id': f'x-dotey:{post_id}',
        'kind': 'post',
        'channel': None,
        'source_id': 'x-dotey',
        'source_name': '宝玉',
        'title': '',
        'summary': comment,
        'body': comment,
        'url': f'https://x.com/dotey/status/{post_id}',
        'image': None,
        'published_at': (published_at or NOW).isoformat(),
        'fetched_at': (fetched_at or NOW).isoformat(),
        'lang': 'zh',
        'blogger': {
            'platform': 'x',
            'handle': 'dotey',
            'display_name': '宝玉',
            'media': [],
            'quote': quote,
        },
    }


# ---------- 1. 公众号同篇 3 次重复去重 ----------

def test_wechat_dedup_merges_three_ids_and_prefers_full_blocks_independent_of_order():
    """MacTalk 同篇 3 种形态（2 个 WeRead MP_WXS_* 短链 + 1 个 WeChat2RSS __biz=* 含 blocks）任意输入顺序都只留含 blocks 的那份。"""
    weread_cover = _wechat_post(
        'MP_WXS_2398460220_WR17h8abc',
        display_name='MacTalk',
        body='只有封面摘录的一小段摘要。',
        url='https://mp.weixin.qq.com/s/WR17h8abc',
        published_at=NOW - timedelta(minutes=3),
        fetched_at=NOW - timedelta(hours=2),
    )
    weread_list = _wechat_post(
        'MP_WXS_2398460220_ii~RjVxyz',
        display_name='MacTalk（池建强）',
        body='微信读书列表接口的简短摘要。',
        url='https://mp.weixin.qq.com/s/ii~RjVxyz',
        published_at=NOW - timedelta(minutes=1),
        fetched_at=NOW - timedelta(hours=1),
    )
    wechat2rss_full = _wechat_post(
        'https://mp.weixin.qq.com/s?__biz=MjM5ODQ2MDIyMA==&mid=2652&idx=1&sn=feed1',
        display_name='MacTalk（池建强）',
        title='  聊聊 AI 时代程序员的新工作流\u200b ',
        body='第一段全文。\n\n第二段全文，包含完整细节。',
        url='https://mp.weixin.qq.com/s?__biz=MjM5ODQ2MDIyMA==&mid=2652&idx=1&sn=feed1',
        published_at=NOW,
        fetched_at=NOW,
        blocks=[
            {'type': 'p', 'text': '第一段全文。'},
            {'type': 'p', 'text': '第二段全文，包含完整细节。'},
        ],
    )
    for perm in itertools.permutations([weread_cover, weread_list, wechat2rss_full]):
        deduped = dedupe_wechat_items(list(perm))
        assert len(deduped) == 1
        assert deduped[0]['id'] == wechat2rss_full['id']
        assert deduped[0]['blocks'] == wechat2rss_full['blocks']

    # 反向：若旧 WeRead 版本反而含 blocks、新 RSS 版本无 blocks，也必须保留含 blocks 版本
    weread_with_blocks = _wechat_post(
        'MP_WXS_2398460220_WRfull',
        display_name='MacTalk',
        body='完整全文第一段。\n\n完整全文第二段。',
        url='https://mp.weixin.qq.com/s/WRfull',
        published_at=NOW - timedelta(minutes=2),
        fetched_at=NOW - timedelta(hours=3),
        blocks=[{'type': 'p', 'text': '完整全文第一段。'}, {'type': 'p', 'text': '完整全文第二段。'}],
    )
    rss_no_blocks = _wechat_post(
        'rss-summary-only',
        body='仅摘要。',
        url='https://mp.weixin.qq.com/s?__biz=MjM5ODQ2MDIyMA==&mid=9999&idx=1&sn=sum',
        published_at=NOW,
        fetched_at=NOW,
    )
    assert dedupe_wechat_items([rss_no_blocks, weread_with_blocks])[0]['id'] == weread_with_blocks['id']


def test_wechat_dedup_never_merges_distinct_cross_account_or_outside_window():
    """同账号不同标题、跨账号同标题、超 24h 同标题、空标题均绝不误删。"""
    part1 = _wechat_post('a1', title='AI 编程实践（上）', url='https://mp.weixin.qq.com/s/a1', published_at=NOW)
    part2 = _wechat_post('a2', title='AI 编程实践（下）', url='https://mp.weixin.qq.com/s/a2', published_at=NOW + timedelta(minutes=2))
    other_acc = _wechat_post(
        'b1',
        handle='乱翻书',
        source_name='乱翻书',
        display_name='乱翻书',
        title='AI 编程实践（上）',
        url='https://mp.weixin.qq.com/s/b1',
        published_at=NOW + timedelta(minutes=1),
    )
    outside_window = _wechat_post(
        'a3',
        title='AI 编程实践（上）',
        url='https://mp.weixin.qq.com/s/a3',
        published_at=NOW - timedelta(hours=25),
    )
    empty1 = _wechat_post('e1', title='', url='https://mp.weixin.qq.com/s/e1', published_at=NOW)
    empty2 = _wechat_post('e2', title='   ', url='https://mp.weixin.qq.com/s/e2', published_at=NOW + timedelta(minutes=1))

    items = [part1, part2, other_acc, outside_window, empty1, empty2]
    deduped = dedupe_wechat_items(items)
    assert [i['id'] for i in deduped] == [i['id'] for i in items]


def test_wechat_dedup_cleans_historical_cache_in_run_and_site_builder(tmp_path, monkeypatch):
    """覆盖既有历史缓存：run.py 刷新与 builder.build() 直接建站都会自动清理 MacTalk 3 次重复。"""
    title = '当我们谈论智能体架构时我们在谈论什么'
    old_cover = _wechat_post(
        'MP_WXS_2398460220_WR17h8old',
        display_name='MacTalk',
        title=title,
        body='旧封面摘录。',
        url='https://mp.weixin.qq.com/s/WR17h8old',
        published_at=NOW - timedelta(minutes=10),
        fetched_at=NOW - timedelta(hours=2),
    )
    old_list = _wechat_post(
        'MP_WXS_2398460220_ii~RjVold',
        display_name='MacTalk（池建强）',
        title=title,
        body='旧列表摘录。',
        url='https://mp.weixin.qq.com/s/ii~RjVold',
        published_at=NOW - timedelta(minutes=8),
        fetched_at=NOW - timedelta(hours=1),
    )
    distinct_older = _wechat_post(
        'MP_WXS_2398460220_older1',
        title='上一篇完全不同的文章',
        body='上一篇正文内容。',
        url='https://mp.weixin.qq.com/s/older1',
        published_at=NOW - timedelta(days=2),
        fetched_at=NOW - timedelta(days=2),
    )
    rss_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>MacTalk</title>
      <item>
        <title>{title}</title>
        <link>https://mp.weixin.qq.com/s?__biz=MjM5ODQ2MDIyMA==&amp;mid=3001&amp;idx=1&amp;sn=full1</link>
        <guid>https://mp.weixin.qq.com/s?__biz=MjM5ODQ2MDIyMA==&amp;mid=3001&amp;idx=1&amp;sn=full1</guid>
        <pubDate>Sun, 20 Dec 2026 11:55:00 +0800</pubDate>
        <description><![CDATA[<p>第一段完整正文。</p><p>第二段完整正文。</p>]]></description>
      </item>
    </channel></rss>'''.encode('utf-8')

    wechat_plat = dict(_platform('wechat'), accounts=[_account('wechat', 'MacTalk')])
    monkeypatch.setattr(runmod, 'load_bloggers', lambda: {'platforms': [wechat_plat]})
    previous = {
        'schema': 'rebang.items/1',
        'producer': 'bloggers',
        'generated_at': (NOW - timedelta(hours=1)).isoformat(),
        'platforms': [{'id': 'wechat', 'status': 'ok', 'accounts': [
            {'handle': 'MacTalk', 'status': 'ok', 'last_ok_at': (NOW - timedelta(hours=1)).isoformat(), 'count': 3},
        ]}],
        'items': [old_cover, old_list, distinct_older],
    }
    env = runmod.run(
        ('wechat',),
        http=lambda _url: rss_xml,
        now=NOW,
        previous=previous,
        opts=runmod.Options(pause=0, limit=2, translator=Translator('cache', Cache(tmp_path / 'c.json'))),
        sleep=lambda _: None,
    )
    assert validate_items_envelope(env) == []
    # 去重后 limit=2 能同时保住「新篇（含 blocks）」和「上一篇不同文章」，不会因 3 份重复挤掉旧文章
    assert len(env['items']) == 2
    assert [i['title'] for i in env['items']] == [title, '上一篇完全不同的文章']
    assert '__biz=MjM5ODQ2MDIyMA==' in env['items'][0]['url']
    assert env['items'][0].get('blocks')
    assert env['platforms'][0]['accounts'][0]['count'] == 2

    # 直接对含 3 份重复的旧 bloggers.json 建站：站内合并层也自动去重，仅输出含 blocks 的版本
    rss_copy = _wechat_post(
        'rss-full',
        title=title,
        body='第一段完整正文。\n\n第二段完整正文。',
        url='https://mp.weixin.qq.com/s?__biz=MjM5ODQ2MDIyMA==&mid=3001&idx=1&sn=full1',
        published_at=NOW,
        fetched_at=NOW,
        blocks=[{'type': 'p', 'text': '第一段完整正文。'}, {'type': 'p', 'text': '第二段完整正文。'}],
    )
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(),
        'items': [old_cover, old_list, rss_copy, distinct_older],
    }, ensure_ascii=False), encoding='utf-8')
    out_dir = tmp_path / 'site'
    with mock.patch.object(site_builder, '_run_archive', lambda items, out_dir, report: None):
        site_builder.build(out_dir, in_dir, now=NOW, web_dir=None, hot_archive_dir=None, brief_archive_dir=None)
    bl = json.loads((out_dir / 'data/bloggers.json').read_text(encoding='utf-8'))
    assert bl['items'] == []
    wechat_items = json.loads((out_dir / 'data/blogger/wechat/all/page-1.json').read_text(encoding='utf-8'))['items']
    assert len(wechat_items) == 2
    assert wechat_items[0]['id'] == rss_copy['id']
    assert len(wechat_items[0]['blocks']) == 2


# ---------- 2. 1,104 字正文灌入 title 根治 ----------

def test_overlong_title_1104_chars_extracts_headline_and_preserves_full_text_and_blocks():
    """1,104 字正文灌入 title 时提取首句/首行（≤80 字），正文/blocks 全量保留不丢字。"""
    first_sentence = '今天聊聊为什么很多团队把大模型接入业务后，反而觉得维护成本越来越高。'
    rest = '这是一段用于模拟公众号小绿书超长正文的合成内容，包含详细分析与实践复盘。' * 31
    full_1104 = (first_sentence + rest)[:1104]
    assert len(full_1104) == 1104

    # 2a) 无 blocks、body 为空或等于 title
    item_plain = _wechat_post('long1', title=full_1104, body='')
    fixed_plain = normalize_overlong_title(item_plain)
    assert fixed_plain['title'] == first_sentence
    assert len(fixed_plain['title']) <= TITLE_EXTRACT_CHARS
    assert fixed_plain['body'] == full_1104
    assert fixed_plain['summary'].startswith(first_sentence)
    assert item_plain['title'] == full_1104  # 不原地篡改入参

    # 2b) blocks 只有图片、缺少正文文字 → 把完整正文段前置进 blocks，不丢正文也不丢图
    img_only = [{'type': 'img', 'src': 'https://mmbiz.qpic.cn/synthetic/pic1.jpg'}]
    item_img = _wechat_post('long2', title=full_1104, body='', blocks=img_only)
    fixed_img = normalize_overlong_title(item_img)
    assert fixed_img['title'] == first_sentence
    assert fixed_img['body'] == full_1104
    assert fixed_img['blocks'][0] == {'type': 'p', 'text': full_1104}
    assert fixed_img['blocks'][1] == img_only[0]

    # 2c) blocks 已含完整正文 → 不重复插入
    existing_blocks = [{'type': 'p', 'text': full_1104}, img_only[0]]
    item_with_blocks = _wechat_post('long3', title=full_1104, body=full_1104, blocks=existing_blocks)
    fixed_with_blocks = normalize_overlong_title(item_with_blocks)
    assert fixed_with_blocks['title'] == first_sentence
    assert fixed_with_blocks['blocks'] == existing_blocks


def test_short_title_boundary_120_chars_zero_change_and_121_triggers():
    """既有短标题（≤120 字）零变化；121 字及无标点/短首句超长标题安全收敛到 ≤80 字且不丢正文。"""
    exact_120 = '甲' * MAX_TITLE_CHARS
    short_item = _wechat_post('s120', title=exact_120, body='正文内容。')
    assert normalize_overlong_title(short_item) is short_item
    assert short_item['title'] == exact_120

    over_121 = '乙' * (MAX_TITLE_CHARS + 1)
    over_item = _wechat_post('s121', title=over_121, body='')
    fixed = normalize_overlong_title(over_item)
    assert len(fixed['title']) <= TITLE_EXTRACT_CHARS
    assert fixed['title'].endswith('…')
    assert fixed['body'] == over_121

    # 多行首行 ≤80 字直接取首行；极短编号/问候不误截成 2 字标题
    multiline = '\n\n第一行简洁标题\n' + '第二行很长的正文内容。' * 20
    assert extract_short_title(multiline) == '第一行简洁标题'
    tiny_lead = '1. 嗨！正式想分享的是关于工程可维护性的长篇思考，后面还有很多具体例子与数据支撑。' + '补充内容。' * 30
    extracted = extract_short_title(tiny_lead)
    assert 8 <= len(extracted) <= TITLE_EXTRACT_CHARS

    # 英文无标点超长标题在词边界处截断，总长 ≤80
    en_long = ' '.join(['architecture'] * 20)
    en_short = extract_short_title(en_long)
    assert len(en_short) <= TITLE_EXTRACT_CHARS and en_short.endswith('…')


def test_overlong_title_normalized_in_feed_weread_and_historical_site_build(tmp_path):
    """feed_posts、weread._to_posts 以及 builder.build 读历史缓存三条链路全部兜底超长标题。"""
    first_sentence = '这是一篇从微信小绿书同步过来的超长无标题图文。'
    full_body = first_sentence + '正文细节段落用于验证超长标题被正确拆分为标题加正文。' * 35
    assert len(full_body) > 500

    xml = f'''<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>MacTalk</title>
      <item>
        <title>{full_body}</title>
        <link>https://mp.weixin.qq.com/s?__biz=MjM5ODQ2MDIyMA==&amp;mid=4001&amp;idx=1&amp;sn=wall1</link>
        <guid>wall1</guid>
        <pubDate>Sun, 20 Dec 2026 11:00:00 +0800</pubDate>
        <description><![CDATA[<img src="https://mmbiz.qpic.cn/synthetic/wall.jpg" data-w="1080" class="rich_pages">]]></description>
      </item>
    </channel></rss>'''.encode('utf-8')
    rss_items = feed_posts(xml, _platform('wechat'), _account('wechat', 'MacTalk'), NOW.isoformat())
    assert len(rss_items) == 1
    assert validate_item(rss_items[0]) == []
    assert rss_items[0]['title'] == first_sentence
    assert rss_items[0]['body'] == full_body
    assert rss_items[0]['blocks'][0] == {'type': 'p', 'text': full_body}
    assert rss_items[0]['blocks'][1]['type'] == 'img'

    wr_items = weread_mod._to_posts([{
        'review_id': 'MP_WXS_2398460220_wall2',
        'title': full_body,
        'published': int(NOW.timestamp()),
        'cover': '',
        'summary': '',
        'url': 'https://mp.weixin.qq.com/s/wall2',
    }], _account('wechat', 'MacTalk'), _platform('wechat'), NOW.isoformat())
    assert len(wr_items) == 1
    assert wr_items[0]['title'] == first_sentence
    assert wr_items[0]['body'] == full_body

    # 历史缓存直接建站
    raw_cached = _wechat_post('hist-wall', title=full_body, body=full_body)
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(),
        'items': [raw_cached],
    }, ensure_ascii=False), encoding='utf-8')
    out_dir = tmp_path / 'site'
    with mock.patch.object(site_builder, '_run_archive', lambda items, out_dir, report: None):
        site_builder.build(out_dir, in_dir, now=NOW, web_dir=None, hot_archive_dir=None, brief_archive_dir=None)
    assert json.loads((out_dir / 'data/bloggers.json').read_text(encoding='utf-8'))['items'] == []
    pub = json.loads((out_dir / 'data/blogger/wechat/all/page-1.json').read_text(encoding='utf-8'))['items'][0]
    assert pub['title'] == first_sentence
    assert pub['body'] == full_body


# ---------- 3. 推特引用久卡「翻译中」排查与修复 ----------

def test_retained_x_quote_missing_from_pending_is_reenqueued_without_leaking_english(tmp_path, monkeypatch):
    """留存 X 卡片的外文引用若 pending.json 漏收/丢失，下一轮自动补入队（已入队时不重复写盘），且绝不裸放英文。"""
    x_plat = dict(_platform('x'), accounts=[_account('x', 'dotey')])
    monkeypatch.setattr(runmod, 'load_bloggers', lambda: {'platforms': [x_plat]})
    secret_quote = 'ELON_QUOTE_SECRET We will launch the next orbital flight test this weekend.'
    retained = _x_quoted_post(quote_text=secret_quote, fetched_at=NOW - timedelta(minutes=30))
    previous = {
        'schema': 'rebang.items/1',
        'producer': 'bloggers',
        'generated_at': (NOW - timedelta(minutes=30)).isoformat(),
        'platforms': [{'id': 'x', 'status': 'ok', 'accounts': [
            {'handle': 'dotey', 'status': 'ok', 'last_ok_at': (NOW - timedelta(minutes=30)).isoformat(), 'count': 1},
        ]}],
        'items': [retained],
    }

    # 空缓存 + 缺失 dump（强制走留存旧卡路径）→ 应把漏收的外文引用自动补进 pending.json
    cache_path = tmp_path / 'cache.json'
    o = runmod.Options(x_dump=str(tmp_path / 'missing-dump'), pause=0,
                       translator=Translator('cache', Cache(cache_path)))
    env = runmod.run(('x',), http=lambda _: b'', now=NOW, previous=previous, opts=o, sleep=lambda _: None)
    assert validate_items_envelope(env) == []

    reloaded = Cache(cache_path)
    q_key = text_key(secret_quote, 'en')
    assert q_key in reloaded.pending
    assert reloaded.pending[q_key]['kind'] == 'quote'

    # 幂等：已在 pending.json 时再次运行不再重复触发 save
    tr2 = Translator('cache', Cache(cache_path))
    saved = []
    monkeypatch.setattr(tr2, 'save', lambda: saved.append(True))
    o2 = runmod.Options(x_dump=str(tmp_path / 'missing-dump'), pause=0, translator=tr2)
    runmod.run(('x',), http=lambda _: b'', now=NOW + timedelta(minutes=5), previous=env, opts=o2, sleep=lambda _: None)
    assert saved == []

    # 2 小时窗口内建站：仍是 pending，零英文外露
    pub = site_item(env['items'][0], now=NOW)
    assert pub is not None
    assert pub['blogger']['quote']['translation_pending'] is True
    assert pub['blogger']['quote']['translation_status'] == 'pending'
    assert pub['blogger']['quote']['text'] == ''
    assert 'ELON_QUOTE_SECRET' not in json.dumps(pub, ensure_ascii=False)


def test_invalid_cached_quote_translation_triggers_single_repair_then_retry_exhausted(tmp_path):
    """缓存命中未通过 public_text() 的坏译文（如原样回显英文）时：触发唯一一次 -x-quote-repair，修好即放行、再败转 retry_exhausted 不假转圈。"""
    raw_quote = 'Grok 4.2 is live today for every subscriber worldwide.'
    bad_zh = 'Grok 4.2 is live today 现已面向全部订阅用户上线。'  # 夹杂未译英文整句，public_text=False
    good_zh = 'Grok 4.2 今日已面向全球所有订阅用户上线。'

    cache_path = tmp_path / 'cache.json'
    cache = Cache(cache_path)
    cache.put(raw_quote, 'en', bad_zh, 'deepseek-flash')
    cache.save()

    # 1) 初次命中坏译文：quote_translation_input 仍识别为需译；translate_quote 入队一次 en-x-quote-repair
    item = _x_quoted_post(quote_text=raw_quote, quote_extra={'text_zh': bad_zh})
    assert quote_translation_input(item['blogger']['quote']) == (raw_quote, 'en')
    tr = Translator('cache', Cache(cache_path))
    translate_quote(item, tr)
    tr.save()
    repair_key = text_key(raw_quote, 'en-x-quote-repair')
    assert repair_key in Cache(cache_path).pending
    assert Cache(cache_path).pending[repair_key]['kind'] == 'quote'

    # 2a) 修复成功：回填有效中文并清掉异常状态，公网完整展示中文引用
    c_ok = Cache(cache_path)
    c_ok.put(raw_quote, 'en-x-quote-repair', good_zh, 'deepseek-flash')
    c_ok.save()
    fixed = runmod._backfill_cached_translation(item, Cache(cache_path))
    assert fixed['blogger']['quote']['text_zh'] == good_zh
    pub_ok = site_item(fixed, now=NOW)
    assert pub_ok['blogger']['quote']['text'] == good_zh
    assert 'translation_pending' not in pub_ok['blogger']['quote']
    assert 'translation_status' not in pub_ok['blogger']['quote']

    # 2b) 修复依然不合规：标记 retry_exhausted，不再无限入队，且下发明确状态而非 translation_pending 假转圈，零英文外露
    cache_path2 = tmp_path / 'cache2.json'
    c_bad = Cache(cache_path2)
    c_bad.put(raw_quote, 'en', bad_zh, 'deepseek-flash')
    c_bad.put(raw_quote, 'en-x-quote-repair', 'Grok 4.2 is live today 依然夹杂未译英文句。', 'deepseek-flash')
    c_bad.save()
    exhausted = runmod._backfill_cached_translation(item, Cache(cache_path2))
    assert exhausted['blogger']['quote']['translation_status'] == 'retry_exhausted'
    assert 'text_zh' not in exhausted['blogger']['quote']

    # 再跑 translate_quote 不得继续入队
    tr_bad = Translator('cache', Cache(cache_path2))
    translate_quote(exhausted, tr_bad)
    assert tr_bad.cache.pending == {}

    pub_bad = site_item(exhausted, now=NOW)
    assert pub_bad is not None
    q_bad = pub_bad['blogger']['quote']
    assert q_bad['text'] == ''
    assert q_bad['translation_status'] == 'retry_exhausted'
    assert 'translation_pending' not in q_bad
    assert 'every subscriber worldwide' not in json.dumps(pub_bad, ensure_ascii=False)


def test_stale_pending_quote_converges_to_unavailable_after_timeout_and_recovers_on_late_fill(tmp_path):
    """超过 2h 未收敛的外文引用转为 unavailable（停止假转圈、零英文外露）；后续译完仍自动恢复为中文引用。"""
    secret = 'STALE_ELON_QUOTE_SECRET Mars transfer window preparations are underway.'
    item = _x_quoted_post(quote_text=secret, fetched_at=NOW, published_at=NOW)

    # 1) 1h 内：仍为 translation_pending=True + translation_status='pending'
    pub_1h = site_item(item, now=NOW + timedelta(hours=1))
    assert pub_1h['blogger']['quote']['translation_pending'] is True
    assert pub_1h['blogger']['quote']['translation_status'] == 'pending'
    assert 'STALE_ELON_QUOTE_SECRET' not in json.dumps(pub_1h, ensure_ascii=False)

    # 2) 超 2h（端到端 builder.build）：转为 unavailable、不再带 translation_pending，整站零英文泄漏
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(),
        'items': [item],
    }, ensure_ascii=False), encoding='utf-8')
    out_dir = tmp_path / 'site'
    later = NOW + QUOTE_TRANSLATION_TIMEOUT + timedelta(minutes=30)
    with mock.patch.object(site_builder, '_run_archive', lambda items, out_dir, report: None):
        site_builder.build(out_dir, in_dir, now=later, web_dir=None, public_base='https://news.example.test',
                           hot_archive_dir=None, brief_archive_dir=None)
    dumped = ''.join(p.read_text(encoding='utf-8') for p in (out_dir / 'data').rglob('*.json')) + (out_dir / 'rss.xml').read_text(encoding='utf-8')
    assert 'STALE_ELON_QUOTE_SECRET' not in dumped
    assert 'Mars transfer window' not in dumped
    assert json.loads((out_dir / 'data/bloggers.json').read_text(encoding='utf-8'))['items'] == []
    q_out = json.loads((out_dir / 'data/blogger/x/all/page-1.json').read_text(encoding='utf-8'))['items'][0]['blogger']['quote']
    assert q_out['text'] == ''
    assert q_out['translation_status'] == 'unavailable'
    assert 'translation_pending' not in q_out
    assert q_out['url'] == item['blogger']['quote']['url']

    # 3) 迟到译文补回后自动升级为中文引用
    item_late = copy.deepcopy(item)
    item_late['blogger']['quote']['translation_status'] = 'unavailable'
    item_late['blogger']['quote']['text_zh'] = '火星发射窗口的准备工作正在推进中。'
    pub_recovered = site_item(item_late, now=later + timedelta(hours=4))
    assert pub_recovered['blogger']['quote']['text'] == '火星发射窗口的准备工作正在推进中。'
    assert 'translation_pending' not in pub_recovered['blogger']['quote']
    assert 'translation_status' not in pub_recovered['blogger']['quote']


def test_pure_foreign_forward_always_blocked_even_after_timeout_or_retry_exhausted():
    """红线守门：英文纯转发（无博主评论）即使超时或超重试也绝不放行、绝不裸放未译英文。"""
    fwd = _x_quoted_post(comment='', quote_kind='forward', fetched_at=NOW - timedelta(hours=6),
                         quote_extra={'translation_status': 'retry_exhausted'})
    assert site_item(fwd, now=NOW) is None


# ---------- 4. 微博兜底健康文案诚实化 ----------

def _weibo_envelope(last_ok_at, post_published_at, *, with_fallback=True):
    weibo_plat = _platform('weibo')
    accounts = []
    for acc in weibo_plat['accounts']:
        row = {
            'handle': acc['handle'],
            'name': acc['name'],
            'status': 'login_expired',
            'error': 'weibo_cookie_expired',
            'last_ok_at': last_ok_at.isoformat(),
            'count': 1 if acc['handle'] == '1233486457' else 0,
            'run_count': 1 if (with_fallback and acc['handle'] == '1233486457') else 0,
        }
        if with_fallback:
            row['fallback'] = 'rsshub'
            row['via'] = 'rsshub.cups.moe'
            row['reason'] = '微博 Cookie 已失效，已降级公共 RSSHub 镜像兜底'
        accounts.append(row)
    item = {
        'id': 'weibo-1233486457:wb-rsshub-1',
        'kind': 'post',
        'channel': None,
        'source_id': 'weibo-1233486457',
        'source_name': '高飞',
        'title': '',
        'summary': '高飞近 24 小时新发布的微博动态。',
        'body': '高飞近 24 小时新发布的微博动态。',
        'url': 'https://weibo.com/1233486457/WbNew1',
        'image': None,
        'published_at': post_published_at.isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'blogger': {
            'platform': 'weibo',
            'handle': '1233486457',
            'display_name': '高飞',
            'media': [],
            'quote': None,
        },
    }
    return {
        'schema': 'rebang.items/1',
        'producer': 'bloggers',
        'generated_at': NOW.isoformat(),
        'platforms': [{
            'id': 'weibo',
            'name': '微博',
            'status': 'login_expired',
            'last_ok_at': last_ok_at.isoformat(),
            'reason': '微博 Cookie 已失效（已降级公共 RSSHub 镜像兜底）' if with_fallback else '微博 Cookie 已失效',
            'accounts': accounts,
        }],
        'items': [item],
    }


def _js_platform_stale_note(platform_obj, now_iso):
    repo_root = Path(__file__).resolve().parents[1]
    script = (
        f"const L = require({json.dumps(str(repo_root / 'web-v11' / 'lib.js'))});"
        f"console.log(JSON.stringify(L.platformStaleNote({json.dumps(platform_obj, ensure_ascii=False)}, new Date({json.dumps(now_iso)}))));"
    )
    out = subprocess.check_output(['node', '-e', script], text=True).strip()
    return json.loads(out)


def test_weibo_login_expired_with_recent_24h_rsshub_fallback_honest_health_and_no_stale_pill(tmp_path):
    """weibo login_expired + RSSHub 产出近 24h 新帖：health.json 保留 login_expired 与诚实文案，前端不再出「停更于 12-16」。"""
    expired_at = datetime.fromisoformat('2026-12-16T20:00:00+08:00')
    recent_post_at = NOW - timedelta(hours=2)
    env = _weibo_envelope(expired_at, recent_post_at, with_fallback=True)

    # 1) health.py 直接校验
    health = build_health([('bloggers.json', env)], env['items'], NOW)
    hwb = next(s for s in health['sources'] if s['id'] == 'weibo')
    assert hwb['status'] == 'login_expired'  # BI 巡检告警保留
    assert hwb['reason'] == WEIBO_FALLBACK_REASON
    assert hwb['issue_since'] == expired_at.isoformat()
    assert hwb['last_ok_at'] == expired_at.isoformat()
    assert all(a['status'] == 'login_expired' and a['reason'] == WEIBO_FALLBACK_REASON for a in hwb['accounts'])
    assert 'rsshub.cups.moe' not in json.dumps(health, ensure_ascii=False)  # 不泄露原始 via

    # 2) 整站构建：bloggers.json 同样保持 login_expired + 诚实文案，且与现有 web-v11/lib.js platformStaleNote 联测返回空串
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'bloggers.json').write_text(json.dumps(env, ensure_ascii=False), encoding='utf-8')
    out_dir = tmp_path / 'site'
    with mock.patch.object(site_builder, '_run_archive', lambda items, out_dir, report: None):
        site_builder.build(out_dir, in_dir, now=NOW, web_dir=None, hot_archive_dir=None, brief_archive_dir=None)
    bl = json.loads((out_dir / 'data/bloggers.json').read_text(encoding='utf-8'))
    bwb = next(p for p in bl['platforms'] if p['id'] == 'weibo')
    assert bwb['status'] == 'login_expired'
    assert bwb['reason'] == WEIBO_FALLBACK_REASON
    assert bwb['fallback'] == 'rsshub'
    assert _js_platform_stale_note(bwb, NOW.isoformat()) == ''


@pytest.mark.parametrize('case,post_offset_hours,with_fallback', [
    ('rsshub_posts_older_than_24h', -30, True),
    ('future_dated_post_rejected', 2, True),
    ('no_rsshub_fallback_marker', -2, False),
])
def test_weibo_login_expired_without_valid_recent_fallback_keeps_stale_note(tmp_path, case, post_offset_hours, with_fallback):
    """无 RSSHub 兜底、兜底帖子超过 24h、或未来时间戳伪造时，回退常规登录失效文案并如实显示「停更于 12-16」。"""
    expired_at = datetime.fromisoformat('2026-12-16T20:00:00+08:00')
    env = _weibo_envelope(expired_at, NOW + timedelta(hours=post_offset_hours), with_fallback=with_fallback)

    health = build_health([('bloggers.json', env)], env['items'], NOW)
    hwb = next(s for s in health['sources'] if s['id'] == 'weibo')
    assert hwb['status'] == 'login_expired'
    assert hwb['reason'] == '微博需要重新登录'

    in_dir = tmp_path / f'in-{case}'
    in_dir.mkdir()
    (in_dir / 'bloggers.json').write_text(json.dumps(env, ensure_ascii=False), encoding='utf-8')
    out_dir = tmp_path / f'site-{case}'
    with mock.patch.object(site_builder, '_run_archive', lambda items, out_dir, report: None):
        site_builder.build(out_dir, in_dir, now=NOW, web_dir=None, hot_archive_dir=None, brief_archive_dir=None)
    bl = json.loads((out_dir / 'data/bloggers.json').read_text(encoding='utf-8'))
    bwb = next(p for p in bl['platforms'] if p['id'] == 'weibo')
    assert bwb['status'] == 'login_expired'
    assert 'fallback' not in bwb
    assert _js_platform_stale_note(bwb, NOW.isoformat()) == '停更于 12-16'

"""Synthetic offline regression suite for item:847 PR-847-B (curated first-party sources & cleanup).

Zero network access, zero real tg.db, zero secrets. Covers:
1. Contract verification:
   - openai-blog & google-blog stay in tools untouched.
   - 403 dead sources france24-en & itsfoss disabled (guardian-world kept disabled after live 403).
   - anthropic-official (/news/) vs anthropic-engineering (/engineering|research/<slug>) zero overlap
     and nav-path (/research/team/*) exclusion.
   - 6 free full-text Chinese sources (lang_hint='zh', provides_blocks on meituan-tech/wallstreetcn/ifanr,
     fallback_date='first_seen' on undated meituan-tech).
   - 13 high-quality English sources with strict cost caps (max_items_per_run=2, initial_backfill_limit=2,
     since='2026-12-19'), explicit provides_blocks=true on full-text RSS/Atom feeds, and extraction-required
     sources placed strictly after pre-existing channel sources to avoid crowding out MAX_FETCH_PER_RUN=40.
   - bloggers.json untouched (Phodal deferred to PR-851-D).
2. Atom type="xhtml" namespace stripping in shiguang.ingest.web (PR #236 Claude nit):
   - Strips both default xmlns="http://www.w3.org/1999/xhtml" and prefixed xmlns:html=... so html_blocks
     extracts structured h/p/pre/ul/img blocks without ns0:/html: tag corruption.
   - Leaves include_raw_html=False behavior untouched.
3. End-to-end synthetic ingest + extraction + Chinese release gate + site build:
   - Free full-text Chinese provides_blocks sources (meituan-tech Run 1 + Run 2 backfill stability,
     wallstreetcn zero SPA fetch, ifanr) use 0 extraction fetches and 0 translation queue slots.
   - English cost-controlled feeds obey since='2026-12-19' and max_items_per_run=2, consume 0
     extraction slots for provides_blocks sources, and stay held when untranslated.
   - Anthropic Official sitemap vs Anthropic Engineering html_list yield 0 duplicate URLs.
   - Disabled sources (france24-en, itsfoss, guardian-world) make 0 HTTP calls and are excluded from
     meta.json web_sources.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from rebang.chinese_news import blocks_text, needs_translation, public_item
from rebang.contract import (
    ITEMS_SCHEMA,
    load_bloggers,
    load_channels,
    source_adapter,
    source_channel,
    validate_items_envelope,
)
from rebang.ingest import core
from rebang.ingest.adapters.first_seen import FirstSeenStore
from rebang.ingest.adapters.html_list_sitemap import collect_html_list, collect_sitemap
from rebang.site import builder as site_builder
from shiguang.ingest import web

NOW = datetime(2026, 12, 20, 10, 0, tzinfo=ZoneInfo('Asia/Shanghai'))

CHINESE_SOURCES = {
    'meituan-tech': ('tech-ai', True),
    'wallstreetcn': ('finance', True),
    'ifanr': ('digital', True),
    'sspai': ('digital', False),
    'bbc-zh': ('current', False),
    'dw-zh': ('current', False),
}

ENGLISH_FULL_RSS_SOURCES = {
    'hamel-dev': 'tech-ai',
    'mcp-blog': 'tools',
    'cloudflare-ai': 'tech-ai',
    'collabfund': 'finance',
    'apricitas': 'finance',
    'chips-and-cheese': 'digital',
    'the-conversation-global': 'current',
    'propublica': 'current',
}

ENGLISH_EXTRACT_SOURCES = {
    'anthropic-engineering': 'tools',
    'a-wealth-of-common-sense': 'finance',
    'notebookcheck-reviews': 'digital',
    'servethehome': 'digital',
    'rest-of-world': 'current',
}

EXISTING_PREFIX_BY_CHANNEL = {
    'current': ['bbc-world', 'guardian-world', 'cna-world', 'france24-en', 'dw-world', 'npr-world'],
    'finance': [
        'of-dollars-and-data', 'liberty-street-economics', 'conversable-economist',
        'chattymoney', 'pekingnology', 'net-interest',
    ],
    'tech-ai': ['mit-news-ai', 'ieee-spectrum', 'nasa-earth', 'github-blog'],
    'digital': ['apple-newsroom', 'android-authority', 'macrumors'],
    'tools': [
        'google-blog', 'openai-blog', 'claude-dev', 'anthropic-official', 'openai-dev-blog',
        'google-deepmind', 'google-developers', 'kimi-blog', 'qwen-blog', 'zhipu-research',
        'claude-cookbooks', 'openai-cookbook', 'github-trending', 'selfhst', 'itsfoss',
    ],
}


def _sources_by_id():
    cfg = load_channels()
    return {s['id']: (c['slug'], s) for c in cfg['channels'] for s in c['sources']}


def _make_rss(title, items):
    parts = []
    for it in items:
        pub = f'<pubDate>{it["pubDate"]}</pubDate>' if it.get('pubDate') else ''
        encoded = f'<content:encoded><![CDATA[{it["content"]}]]></content:encoded>' if it.get('content') else ''
        desc = f'<description><![CDATA[{it.get("desc", "")}]]></description>'
        parts.append(
            f'<item><title>{it["title"]}</title><link>{it["url"]}</link>'
            f'<guid>{it["guid"]}</guid>{pub}{desc}{encoded}</item>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
        f'<channel><title>{title}</title>' + ''.join(parts) + '</channel></rss>'
    ).encode('utf-8')


def _make_atom(title, entries):
    parts = []
    for e in entries:
        parts.append(
            f'<entry><id>{e["id"]}</id><title>{e["title"]}</title>'
            f'<link rel="alternate" href="{e["url"]}"/>'
            f'<published>{e["published"]}</published><updated>{e["published"]}</updated>'
            f'<content type="html"><![CDATA[{e["content"]}]]></content></entry>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<feed xmlns="http://www.w3.org/2005/Atom"><title>{title}</title>'
        + ''.join(parts)
        + '</feed>'
    ).encode('utf-8')


def _article_html(title, paragraphs):
    body = ''.join(f'<p>{p}</p>' for p in paragraphs)
    return (
        f'<!doctype html><html><head><title>{title}</title></head>'
        f'<body><article><h1>{title}</h1>{body}</article></body></html>'
    ).encode('utf-8')


# ---------------------------------------------------------------------------
# 1. channels.json contract, cleanup, cost caps & ordering invariants
# ---------------------------------------------------------------------------


def test_pr847_b_channel_contract_cleanup_and_stability():
    cfg = load_channels()
    by_id = _sources_by_id()
    by_slug = {c['slug']: c['sources'] for c in cfg['channels']}

    # openai-blog & google-blog stay untouched in tools (official-blog).
    for sid, expected_url in (
        ('google-blog', 'https://blog.google/innovation-and-ai/technology/ai/rss/'),
        ('openai-blog', 'https://openai.com/news/rss.xml'),
    ):
        slug, src = by_id[sid]
        assert slug == 'tools'
        assert src['url'] == expected_url
        assert src.get('source_group') == 'official-blog'
        assert src.get('enabled', True) is True

    # 403 dead sources disabled (guardian-world kept disabled due to live Chrome-UA 403).
    for sid in ('france24-en', 'itsfoss', 'guardian-world'):
        assert sid in by_id
        assert by_id[sid][1].get('enabled') is False

    # Anthropic official vs Anthropic Engineering: zero URL overlap & excludes /research/team/*.
    ant_off = by_id['anthropic-official'][1]
    ant_eng = by_id['anthropic-engineering'][1]
    assert by_id['anthropic-engineering'][0] == 'tools'
    assert ant_eng.get('source_group') == 'official-blog'
    assert source_adapter(ant_eng) == 'html_list'
    assert ant_eng['url'] == 'https://www.anthropic.com/engineering'

    off_re = re.compile(ant_off['adapter_config']['url_pattern'])
    eng_re = re.compile(ant_eng['adapter_config']['url_pattern'])
    sample_urls = [
        'https://www.anthropic.com/news/expanding-safeguards-ai-research',
        'https://www.anthropic.com/research/migrating-api-to-rust',
        'https://www.anthropic.com/engineering/building-effective-agents',
        'https://www.anthropic.com/research/team/alignment',
        'https://www.anthropic.com/research/team/frontier-red-team',
    ]
    for url in sample_urls:
        assert not (off_re.search(url) and eng_re.search(url)), f'overlap on {url}'
    assert off_re.search(sample_urls[0]) and not eng_re.search(sample_urls[0])
    assert eng_re.search(sample_urls[1]) and not off_re.search(sample_urls[1])
    assert eng_re.search(sample_urls[2]) and not off_re.search(sample_urls[2])
    assert not off_re.search(sample_urls[3]) and not eng_re.search(sample_urls[3])
    assert not off_re.search(sample_urls[4]) and not eng_re.search(sample_urls[4])

    # 6 free full-text Chinese sources.
    for sid, (expected_slug, expect_blocks) in CHINESE_SOURCES.items():
        slug, src = by_id[sid]
        assert slug == expected_slug
        assert src.get('enabled', True) is True
        assert src.get('lang_hint') == 'zh'
        opts = src.get('adapter_config') or {}
        if expect_blocks:
            assert opts.get('provides_blocks') is True
            assert 'require_full' not in opts
        else:
            assert opts.get('provides_blocks') is not True
            assert opts.get('max_items_per_run', 99) <= 5
    assert by_id['meituan-tech'][1]['adapter_config'].get('fallback_date') == 'first_seen'

    # 13 high-quality English sources: strict cost control + provides_blocks split.
    for sid, expected_slug in ENGLISH_FULL_RSS_SOURCES.items():
        slug, src = by_id[sid]
        assert slug == expected_slug
        assert src.get('enabled', True) is True
        assert src.get('lang_hint') is None
        opts = src.get('adapter_config') or {}
        assert opts.get('provides_blocks') is True
        assert 'require_full' not in opts
        assert opts.get('since') == '2026-12-19'
        assert opts.get('initial_backfill_limit') == 2
        assert opts.get('max_items_per_run') == 2

    for sid, expected_slug in ENGLISH_EXTRACT_SOURCES.items():
        slug, src = by_id[sid]
        assert slug == expected_slug
        assert src.get('enabled', True) is True
        assert src.get('lang_hint') is None
        opts = src.get('adapter_config') or {}
        assert opts.get('provides_blocks') is not True
        assert opts.get('require_full') is True
        assert opts.get('since') == '2026-12-19'
        assert opts.get('initial_backfill_limit') == 2
        assert opts.get('max_items_per_run') == 2

    # Pre-existing sources remain strictly ahead of all newly added sources in every channel
    # so new extraction-required sources cannot crowd out MAX_FETCH_PER_RUN=40.
    for slug, prefix in EXISTING_PREFIX_BY_CHANNEL.items():
        ids = [s['id'] for s in by_slug[slug]]
        assert ids[:len(prefix)] == prefix

    # Unique IDs and URLs; bloggers.json untouched.
    all_sources = [s for c in cfg['channels'] for s in c['sources']]
    assert len(all_sources) == len({s['id'] for s in all_sources})
    urls = [s['url'] for s in all_sources if s.get('url')]
    assert len(urls) == len(set(urls))
    blogger_counts = {p['id']: len(p['accounts']) for p in load_bloggers()['platforms']}
    assert blogger_counts == {'telegram': 19, 'x': 69, 'blog': 21, 'jike': 13, 'weibo': 9, 'wechat': 8, 'youtube': 17}


# ---------------------------------------------------------------------------
# 2. Atom type="xhtml" namespace stripping (PR #236 Claude nit)
# ---------------------------------------------------------------------------


def test_atom_xhtml_namespace_stripped_for_provides_blocks():
    para_a = (
        'Structured Agent architecture requires deterministic memory boundaries, explicit tool schemas, '
        'and reproducible evaluation pipelines across staging and production deployments. ' * 3
    ).strip()
    para_b = (
        'When Atom feeds embed inline XHTML nodes, ElementTree preserves the XHTML namespace prefix '
        'unless stripped before HTML parsing, which otherwise hides paragraphs and headings from html_blocks. ' * 3
    ).strip()
    atom_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:html="http://www.w3.org/1999/xhtml">
  <title>Synthetic XHTML Atom</title>
  <entry>
    <id>urn:xhtml:default-ns</id>
    <title>Default XHTML Namespace Entry</title>
    <link rel="alternate" href="https://example.test/xhtml-default"/>
    <published>2026-12-19T12:00:00Z</published>
    <content type="xhtml">
      <div xmlns="http://www.w3.org/1999/xhtml">
        <h2>Section One</h2>
        <p>{para_a}</p>
        <pre><code>def evaluate(agent):\n    return agent.score()</code></pre>
        <ul><li>Step one verification</li><li>Step two verification</li></ul>
        <img src="https://example.test/diagram.png" alt="Architecture diagram"/>
      </div>
    </content>
  </entry>
  <entry>
    <id>urn:xhtml:prefixed-ns</id>
    <title>Prefixed HTML Namespace Entry</title>
    <link rel="alternate" href="https://example.test/xhtml-prefixed"/>
    <published>2026-12-19T11:00:00Z</published>
    <content type="xhtml">
      <html:div>
        <html:h2>Prefixed Heading</html:h2>
        <html:p>{para_b}</html:p>
      </html:div>
    </content>
  </entry>
</feed>""".encode('utf-8')

    # Default include_raw_html=False remains unchanged (no raw_html key).
    default_entries = web.parse(atom_xml)
    assert len(default_entries) == 2
    assert all('raw_html' not in e for e in default_entries)

    # include_raw_html=True strips default and prefixed XHTML namespaces cleanly.
    raw_entries = web.parse(atom_xml, include_raw_html=True)
    for entry in raw_entries:
        rh = entry.get('raw_html', '')
        assert 'http://www.w3.org/1999/xhtml' not in rh
        assert 'ns0:' not in rh
        assert 'html:' not in rh
        assert '<p>' in rh and '<h2>' in rh

    # End-to-end parse_feed(..., provides_blocks=True) produces valid structured blocks.
    parsed = core.parse_feed(atom_xml, 'https://example.test/feed.atom', provides_blocks=True)
    assert len(parsed) == 2
    by_id = {e['id']: e for e in parsed}
    default_blocks = by_id['urn:xhtml:default-ns'].get('blocks')
    prefixed_blocks = by_id['urn:xhtml:prefixed-ns'].get('blocks')
    assert default_blocks and len(blocks_text(default_blocks)) >= 300
    assert {'h', 'p', 'pre', 'ul', 'img'} <= {b['type'] for b in default_blocks}
    assert prefixed_blocks and len(blocks_text(prefixed_blocks)) >= 300
    assert {'h', 'p'} <= {b['type'] for b in prefixed_blocks}


# ---------------------------------------------------------------------------
# 3. Free full-text Chinese sources: 0 extraction, 0 translation, Run 2 stable
# ---------------------------------------------------------------------------


def test_chinese_provides_blocks_zero_extraction_and_zero_translation(tmp_path):
    zh_long_mt = (
        '<p>本文系统介绍在搜索运营场景中引入本体（Ontology）建模以提升 Agent 自主取数与指标口径一致性的工程实践。'
        '面对复杂业务表结构与多口径指标，传统提示词拼接方案容易产生字段误用与统计偏差，而本体层将业务实体、属性约束与计算口径沉淀为可校验契约。</p>'
        '<p>通过统一实体定义、关系约束与离线评测闭环，团队将多步工具调用准确率提升至生产可用水平，并显著降低维护成本。'
        '在真实回放集上，引入本体检索与静态校验器后，关键查询的一次通过率提升超过三成，同时显著减少长上下文无效消耗。</p>'
        '<p>在工程落地细节上，研发团队将指标血缘、维度枚举值与权限过滤规则全部纳入版本化元数据仓库，每次变更均触发合成样例回归测试，'
        '避免上游数仓表结构微调引起线上问答静默漂移。在多轮交互中，推理层先生成结构化查询计划，再交由确定性执行器完成只读取数。</p>'
        '<p>在上线验证阶段，所有查询均经只读沙箱校验与确定性回归测试，确保业务指标零漂移、零误算，'
        '为后续多智能体协同分析、异常归因与自动日报生成打下稳定可靠的工程底座。</p>'
    )
    zh_long_wscn = (
        '<p>高盛最新研报指出，北美数据中心电力并网审批与州议会会期正成为 AI 基础设施资本开支的关键节奏约束。'
        '从弗吉尼亚到得克萨斯，变电站扩容周期与区域配电网审批进度正在直接决定大型云厂商明后两年的算力上线窗口。</p>'
        '<p>多位行业分析师预计，随着高效推理芯片与液冷机柜交付加速，2027 年算力投资结构将进一步向推理集群倾斜。'
        '在资本开支回报率考核趋严的背景下，单瓦特推理吞吐量与电力合约稳定性成为机构调研最核心的财务指标。</p>'
        '<p>从二级市场定价来看，电力设备、燃气轮机与模块化配电系统板块的订单可见度已延伸至未来三年，'
        '而部分缺乏长期购电协议保障的二线算力园区则面临融资成本抬升与上架率不及预期的双重压力。</p>'
        '<p>与此同时，国内晶圆制造与配套储能设备订单持续回暖，产业链盈利预期逐步改善，'
        '具备高电压等级变压器与海外交付资质的龙头企业正迎来新一轮景气周期与估值重塑。</p>'
        '<p>机构普遍认为，接下来两个季度应重点跟踪头部云厂商实际并网容量、电力资本开支指引以及推理服务毛利率变化，'
        '以此区分真正具备现金流兑现能力的基础设施资产与短期情绪驱动的题材标的。</p>'
    )
    zh_long_ifanr = (
        '<p>新一代桌面级芯片在本地大模型推理和续航表现上均实现明显跃升，为轻量级便携设备带来更稳定的创作体验。'
        '借助更高内存带宽与新一代神经网络引擎，本地运行多模态模型与长文档总结时的首字延迟大幅缩短。</p>'
        '<p>实测显示，在连续两小时多轨视频剪辑与本地代码补全负载下，机身温度与风扇噪音依旧保持克制。'
        '屏幕亮度一致性、扬声器声场与接口扩展能力也延续了同价位标杆水准，外接高刷显示器无明显掉帧。</p>'
        '<p>在续航专项测试中，开启中等屏幕亮度并持续进行文档编辑、网页浏览与本地语音转写任务，整机依然能够稳定覆盖全天高强度移动办公需求，'
        '搭配紧凑型氮化镓充电器在半小时内即可补充过半电量，显著缓解差旅场景下的电量焦虑。</p>'
        '<p>对于追求长续航与静音办公的用户而言，这一代硬件的综合能效比具有较高参考价值，'
        '尤其适合日常高频使用本地 AI 工具链、多窗口开发与跨平台文档协作的移动生产力人群。</p>'
        '<p>综合售价与三年周期的折旧成本来看，基础高内存版本已经能够覆盖绝大多数开发与内容创作场景，'
        '无需盲目追高顶配规格，将预算留给外接高色准显示器与高速雷电扩展坞会带来更直观的日常体验提升。</p>'
    )

    # Meituan RSS deliberately omits <pubDate> on <item>, matching live VuePress feed.
    meituan_rss = _make_rss('美团技术团队', [
        {
            'title': f'美团 Agent 工程实践第 {i} 篇：本体建模与评测',
            'url': f'https://tech.meituan.com/2026/12/10/agent-practice-{i}.html',
            'guid': f'https://tech.meituan.com/2026/12/10/agent-practice-{i}.html',
            'desc': '本文分享美团在 Agent 工程落地与评测闭环中的核心实践。',
            'content': zh_long_mt,
        }
        for i in range(1, 8)  # 7 undated items -> initial_backfill_limit=5 admits top 5
    ])
    wscn_rss = _make_rss('华尔街见闻', [{
        'title': 'AI 基建资本开支新变量：电网审批与推理集群',
        'url': 'https://wallstreetcn.com/articles/3788999',
        'guid': 'wscn-3788999',
        'pubDate': 'Sat, 19 Dec 2026 11:00:00 +0000',
        'desc': '高盛最新研报分析 AI 数据中心并网约束。',
        'content': zh_long_wscn,
    }])
    ifanr_rss = _make_rss('爱范儿', [{
        'title': '新一代芯片深度实测：本地 AI 推理与续航双突破',
        'url': 'https://www.ifanr.com/1702999',
        'guid': 'ifanr-1702999',
        'pubDate': 'Sat, 19 Dec 2026 10:00:00 +0000',
        'desc': '新一代桌面级芯片实测表现。',
        'content': zh_long_ifanr,
    }])

    feed_map = {
        'https://tech.meituan.com/rss.xml': meituan_rss,
        'https://dedicated.wallstreetcn.com/rss.xml': wscn_rss,
        'https://www.ifanr.com/feed': ifanr_rss,
    }
    fetched_urls = []

    def fake_http(url, now):
        fetched_urls.append(url)
        if url in feed_map:
            return feed_map[url]
        raise AssertionError(f'unexpected HTTP fetch (must not scrape article/SPA or disabled feeds): {url}')

    # Restrict channels to these 3 + disabled sources to isolate behavior cleanly.
    by_id = _sources_by_id()
    subset_cfg = {
        'schema': 'rebang.channels/1',
        'channels': [
            {'slug': 'current', 'name': '时事', 'order': 1, 'sources': [
                by_id['guardian-world'][1], by_id['france24-en'][1],
            ]},
            {'slug': 'finance', 'name': '财经', 'order': 2, 'sources': [by_id['wallstreetcn'][1]]},
            {'slug': 'tech-ai', 'name': '科技与 AI', 'order': 3, 'sources': [by_id['meituan-tech'][1]]},
            {'slug': 'digital', 'name': '数码', 'order': 4, 'sources': [by_id['ifanr'][1]]},
            {'slug': 'tools', 'name': '工具与项目', 'order': 5, 'sources': [by_id['itsfoss'][1]]},
        ],
        'excluded_sources': [],
        'highlights': {'source_id': 'hot-daily', 'name': '今日重点', 'rule': 'test'},
    }

    cache_dir = tmp_path / 'cache'
    missing_db = tmp_path / 'missing-tg.db'
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(core, 'load_channels', lambda: subset_cfg)
        # Run 1
        env1 = core.collect(
            NOW, fetch=True, db=missing_db, cache=cache_dir, http_get=fake_http,
            inbox_loader=lambda _: [], translator=None,
        )
        # Run 2 (1 hour later): undated Meituan backfill items MUST NOT clear to 0!
        env2 = core.collect(
            NOW + timedelta(hours=1), fetch=True, db=missing_db, cache=cache_dir, http_get=fake_http,
            inbox_loader=lambda _: [], translator=None,
        )

    assert validate_items_envelope(env1) == []
    assert validate_items_envelope(env2) == []

    # Strictly 0 article-page fetches (only the 3 feed URLs across 2 runs = 6 calls) & 0 disabled fetches.
    assert set(fetched_urls) == set(feed_map)
    assert env1['extraction']['fetched'] == 0
    assert env2['extraction']['fetched'] == 0
    assert env1['extraction']['considered'] == 0

    mt_run1 = [i for i in env1['items'] if i['source_id'] == 'meituan-tech']
    mt_run2 = [i for i in env2['items'] if i['source_id'] == 'meituan-tech']
    assert len(mt_run1) == 5
    assert len(mt_run2) == 5
    assert {i['id'] for i in mt_run1} == {i['id'] for i in mt_run2}

    wscn_items = [i for i in env1['items'] if i['source_id'] == 'wallstreetcn']
    ifanr_items = [i for i in env1['items'] if i['source_id'] == 'ifanr']
    assert len(wscn_items) == 1 and len(ifanr_items) == 1

    for item in mt_run1 + wscn_items + ifanr_items:
        assert item['lang'] == 'zh'
        assert item.get('web_body_source') == 'article'
        assert item.get('blocks') and len(blocks_text(item['blocks'])) >= 100
        assert needs_translation(item) is False
        pub = public_item(item)
        assert pub is not None and pub['title'] == item['title']

    # Disabled sources emitted 0 items and 0 statuses.
    status_ids = {s['id'] for s in env1['sources']}
    for disabled_id in ('france24-en', 'itsfoss', 'guardian-world'):
        assert disabled_id not in status_ids


# ---------------------------------------------------------------------------
# 4. English cost control (since + max_items_per_run=2) & extraction ordering
# ---------------------------------------------------------------------------


def test_english_cost_control_limits_since_and_zero_crowdout(tmp_path):
    long_en_html = (
        '<h2>Engineering Deep Dive</h2>'
        '<p>' + ('Evaluating autonomous coding agents in production requires deterministic benchmarks, '
                 'isolated sandboxes, and reproducible telemetry across every tool invocation. ' * 5) + '</p>'
        '<p>' + ('Careful memory compaction and explicit contract validation prevent silent regressions '
                 'while keeping token consumption bounded under strict operational budgets. ' * 5) + '</p>'
    )

    def _six_dated_entries(prefix, base_url, *, full_html):
        dates = [
            ('Sat, 19 Dec 2026 20:00:00 +0000', '2026-12-19T20:00:00Z'),
            ('Sat, 19 Dec 2026 16:00:00 +0000', '2026-12-19T16:00:00Z'),
            ('Sat, 19 Dec 2026 12:00:00 +0000', '2026-12-19T12:00:00Z'),  # 3rd on 12-19 -> capped by max=2
            ('Fri, 18 Dec 2026 12:00:00 +0000', '2026-12-18T12:00:00Z'),  # before since=2026-12-19 -> filtered
            ('Thu, 17 Dec 2026 12:00:00 +0000', '2026-12-17T12:00:00Z'),
            ('Wed, 16 Dec 2026 12:00:00 +0000', '2026-12-16T12:00:00Z'),
        ]
        out = []
        for idx, (rfc, iso) in enumerate(dates, 1):
            out.append({
                'id': f'{prefix}-{idx}',
                'guid': f'{prefix}-{idx}',
                'title': f'{prefix} Engineering Report #{idx}',
                'url': f'{base_url}/post-{idx}',
                'pubDate': rfc,
                'published': iso,
                'desc': f'Short summary teaser for {prefix} post #{idx}.',
                'content': long_en_html if full_html else '',
            })
        return out

    by_id = _sources_by_id()
    feed_payloads = {}
    article_payloads = {}
    for sid in ENGLISH_FULL_RSS_SOURCES:
        src = by_id[sid][1]
        base = f'https://{sid}.example.test'
        entries = _six_dated_entries(sid, base, full_html=True)
        if sid == 'the-conversation-global':
            feed_payloads[src['url']] = _make_atom(src['name'], entries)
        else:
            feed_payloads[src['url']] = _make_rss(src['name'], entries)

    extract_rss_sids = ('a-wealth-of-common-sense', 'notebookcheck-reviews', 'servethehome', 'rest-of-world')
    for sid in extract_rss_sids:
        src = by_id[sid][1]
        base = f'https://{sid}.example.test'
        entries = _six_dated_entries(sid, base, full_html=False)
        feed_payloads[src['url']] = _make_rss(src['name'], entries)
        for e in entries:
            article_payloads[e['url']] = _article_html(
                e['title'],
                [
                    'This synthetic hardware and economics review provides complete technical measurements '
                    'across power draw, latency, throughput, and sustained thermal performance under load. ' * 4,
                    'Independent verification confirms all benchmark numbers were collected on clean hardware '
                    'without vendor tuning or undisclosed preview restrictions. ' * 4,
                ],
            )

    article_fetch_urls = []

    def fake_http(url, now):
        if url in feed_payloads:
            return feed_payloads[url]
        if url in article_payloads:
            article_fetch_urls.append(url)
            return article_payloads[url]
        raise AssertionError(f'unexpected URL fetched: {url}')

    subset_cfg = {
        'schema': 'rebang.channels/1',
        'channels': [
            {'slug': slug, 'name': slug, 'order': order, 'sources': [
                by_id[sid][1]
                for sid in (*ENGLISH_FULL_RSS_SOURCES, *extract_rss_sids)
                if by_id[sid][0] == slug
            ]}
            for order, slug in enumerate(('current', 'finance', 'tech-ai', 'digital', 'tools'), 1)
        ],
        'excluded_sources': [],
        'highlights': {'source_id': 'hot-daily', 'name': '今日重点', 'rule': 'test'},
    }

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(core, 'load_channels', lambda: subset_cfg)
        env = core.collect(
            NOW, fetch=True, db=tmp_path / 'missing.db', cache=tmp_path / 'cache',
            http_get=fake_http, inbox_loader=lambda _: [], translator=None,
        )

    assert validate_items_envelope(env) == []

    # Every English source emits strictly <= 2 items and none older than 2026-12-19.
    counts = {}
    for item in env['items']:
        sid = item['source_id']
        counts[sid] = counts.get(sid, 0) + 1
        assert item['published_at'] >= '2026-12-19T00:00:00'
        assert item.get('web_body_source') == 'article'
        assert item.get('blocks')
        # Untranslated English items are strictly held from public release.
        assert public_item(item) is None

    for sid in (*ENGLISH_FULL_RSS_SOURCES, *extract_rss_sids):
        assert counts.get(sid) == 2, f'{sid} expected 2 items, got {counts.get(sid)}'

    # All 8 provides_blocks English sources consumed ZERO extraction fetches!
    for url in article_fetch_urls:
        for sid in ENGLISH_FULL_RSS_SOURCES:
            assert sid not in url
    # Only the 4 summary English RSS sources × 2 items = 8 article fetches total.
    assert len(article_fetch_urls) == len(extract_rss_sids) * 2
    assert env['extraction']['fetched'] == len(extract_rss_sids) * 2


# ---------------------------------------------------------------------------
# 5. Anthropic Official vs Anthropic Engineering zero overlap + builder meta
# ---------------------------------------------------------------------------


def test_anthropic_official_and_engineering_zero_overlap_and_site_meta(tmp_path, monkeypatch):
    by_id = _sources_by_id()
    ant_off = by_id['anthropic-official'][1]
    ant_eng = by_id['anthropic-engineering'][1]

    sitemap_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://www.anthropic.com/news/model-launch-2026</loc><lastmod>2026-12-19T12:00:00Z</lastmod></url>
  <url><loc>https://www.anthropic.com/research/migrating-api-to-rust</loc><lastmod>2026-12-19T11:00:00Z</lastmod></url>
  <url><loc>https://www.anthropic.com/research/components-of-agent-memory</loc><lastmod>2026-12-19T10:00:00Z</lastmod></url>
  <url><loc>https://www.anthropic.com/research/team/alignment</loc><lastmod>2026-12-19T09:00:00Z</lastmod></url>
</urlset>"""
    eng_html = b"""<!doctype html><html><body>
  <main>
    <a href="/research/migrating-api-to-rust">Migrating our Messages API to Rust</a>
    <a href="/research/components-of-agent-memory">The components of agent memory</a>
    <a href="/research/effective-context-engineering">Effective context engineering</a>
    <a href="/research/team/alignment">Alignment Team</a>
    <a href="/news/model-launch-2026">Model Launch 2026</a>
  </main>
</body></html>"""

    def restricted_fetch(url, *, allowed_hosts=None, max_bytes=5 * 1024 * 1024):
        if url == ant_off['url']:
            return sitemap_xml
        if url == ant_eng['url']:
            return eng_html
        raise AssertionError(f'unexpected URL: {url}')

    store = FirstSeenStore(tmp_path / 'first_seen.json')
    off_entries = collect_sitemap(ant_off, fetch_fn=restricted_fetch, now=NOW, first_seen_store=store)
    eng_entries = collect_html_list(ant_eng, fetch_fn=restricted_fetch, now=NOW, first_seen_store=store)

    off_urls = [e['url'] for e in off_entries]
    eng_urls = [e['url'] for e in eng_entries]
    assert off_urls == ['https://www.anthropic.com/news/model-launch-2026']
    assert eng_urls == [
        'https://www.anthropic.com/research/migrating-api-to-rust',
        'https://www.anthropic.com/research/components-of-agent-memory',
    ]
    assert set(off_urls).isdisjoint(eng_urls)

    # Site builder emits all new enabled web sources in meta.web_sources, excludes disabled 403 sources,
    # and assigns anthropic-engineering (official-blog) & mcp-blog (oss-tools) to the right tools groups.
    monkeypatch.setattr(site_builder, '_run_archive', lambda items, out, report: report.update(archive='skip'))
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    envelope = {
        'schema': ITEMS_SCHEMA,
        'producer': 'ingest',
        'generated_at': NOW.isoformat(),
        'items': [{
            'id': 'meituan-tech:1',
            'kind': 'news',
            'channel': 'tech-ai',
            'source_id': 'meituan-tech',
            'source_name': '美团技术团队',
            'title': '美团本体建模实践',
            'summary': '通过本体建模让智能体理解业务指标口径并稳定取数。',
            'body': '通过本体建模让智能体理解业务指标口径并稳定取数，结合离线评测闭环保障生产质量。',
            'blocks': [{'type': 'p', 'text': '通过本体建模让智能体理解业务指标口径并稳定取数，结合离线评测闭环保障生产质量。'}],
            'url': 'https://tech.meituan.com/2026/12/10/agent-ontology.html',
            'image': None,
            'published_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
        }],
    }
    (in_dir / 'ingest.json').write_text(json.dumps(envelope, ensure_ascii=False), encoding='utf-8')
    out_dir = tmp_path / 'site'
    site_builder.build(out_dir, in_dir, now=NOW, hot_archive_dir=tmp_path / 'hot')

    meta = json.loads((out_dir / 'data' / 'meta.json').read_text(encoding='utf-8'))
    web_sources = set(meta['web_sources'])
    for sid in (*CHINESE_SOURCES, *ENGLISH_FULL_RSS_SOURCES, *ENGLISH_EXTRACT_SOURCES):
        assert sid in web_sources
    for disabled_id in ('france24-en', 'itsfoss', 'guardian-world'):
        assert disabled_id not in web_sources
    assert meta['source_groups']['anthropic-engineering'] == 'official-blog'
    assert meta['source_groups']['mcp-blog'] == 'oss-tools'

"""PR-W3a (item:840): 多图、srcset / data-srcset / <picture> / 懒加载属性安全解析与红队回归测试。纯离线。"""
from bs4 import BeautifulSoup
import pytest

from rebang.bloggers.common import _img_block, html_blocks, unwrap_image_url
from rebang.contract import load_channels, validate_item

BASE_URL = 'https://news.example.com/2026/article/story-1'


def _img_srcs(html, base_url=BASE_URL, *, wechat=False):
    return [b['src'] for b in html_blocks(html, base_url, wechat=wechat) if b['type'] == 'img']


# ---------- 1. 安全红队：恶意协议、凭据 URL、控制符、畸形输入、DoS 上限 ----------


@pytest.mark.parametrize('bad_url', [
    'javascript:alert(1)',
    'JAVASCRIPT:alert(1)',
    'data:image/svg+xml;base64,PHN2Zz4=',
    'data:image/svg+xml,%3Csvg%20xmlns=%22http://www.w3.org/2000/svg%22/%3E',
    'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7',
    'file:///etc/passwd',
    'vbscript:msgbox(1)',
    'about:blank',
    '#placeholder',
    'https://user:pass@evil.com/a.jpg',
    'https://user@evil.com/a.jpg',
    'https://:pass@evil.com/a.jpg',
    'https://@evil.com/a.jpg',
    'https://cdn.example.com:0/a.jpg',
    'https://cdn.example.com:99999/a.jpg',
    'http://[invalid/a.jpg',
    'https://cdn.example.com/a\\b.jpg',
    'https://cdn.example.com/a.jpg\r\nX-Inject: 1',
    'https://cdn.example.com/has space.jpg',
])
def test_redteam_unsafe_urls_rejected_in_src_and_fallback_attrs(bad_url):
    soup = BeautifulSoup(f'<img src="{bad_url}">', 'html.parser')
    assert _img_block(soup.find('img'), BASE_URL) is None

    # 若高优属性为恶意/占位 URL，平滑跳过并继续解析下一个合法候选，绝不抛异常或整张丢弃
    html = (
        f'<p>前文</p>'
        f'<img data-src="{bad_url}" data-lazy-src="{bad_url}" '
        f'srcset="{bad_url} 1600w, https://cdn.example.com/safe-800.jpg 800w" '
        f'src="{bad_url}">'
    )
    assert _img_srcs(html) == ['https://cdn.example.com/safe-800.jpg']


def test_redteam_data_svg_src_placeholder_recovers_real_https_from_srcset():
    html = (
        '<p>正文段落</p>'
        '<img src="data:image/svg+xml,%3Csvg%20xmlns=\'http://www.w3.org/2000/svg\'%20viewBox=\'0%200%20800%20450\'/%3E" '
        'srcset="https://cdn.example.com/hero-400.jpg 400w, https://cdn.example.com/hero-1200.jpg 1200w" '
        'alt="主图">'
    )
    blocks = html_blocks(html, BASE_URL)
    assert blocks == [
        {'type': 'p', 'text': '正文段落'},
        {'type': 'img', 'src': 'https://cdn.example.com/hero-1200.jpg', 'alt': '主图'},
    ]


def test_redteam_data_svg_with_spaces_and_commas_in_srcset_does_not_leak_or_crash():
    html = (
        '<img srcset="data:image/svg+xml,<svg xmlns=\'http://www.w3.org/2000/svg\' viewBox=\'0,0,10,10\'></svg> 1x, '
        'https://cdn.example.com/real.jpg 2x">'
    )
    assert _img_srcs(html) == ['https://cdn.example.com/real.jpg']

    only_svg = (
        '<img srcset="data:image/svg+xml,<svg xmlns=\'http://www.w3.org/2000/svg\' viewBox=\'0,0,10,10\'></svg>">'
    )
    assert _img_srcs(only_svg) == []


def test_redteam_credentialed_url_inside_wechat_img_proxy_not_unwrapped():
    proxy_cred = 'https://wechat2rss.xlab.app/img-proxy/?u=https%3A%2F%2Fuser%3Apass%40evil.com%2Fa.jpg'
    assert unwrap_image_url(proxy_cred) == proxy_cred
    proxy_js = 'https://wechat2rss.xlab.app/img-proxy/?u=javascript%3Aalert(1)'
    assert unwrap_image_url(proxy_js) == proxy_js


def test_redteam_srcset_100_candidates_capped_at_16():
    cands = ', '.join(f'https://cdn.example.com/img-{i}.jpg {i * 100}w' for i in range(1, 101))
    html = f'<img srcset="{cands}">'
    # 仅解析前 16 个候选（100w..1600w），不扫描 17..100
    assert _img_srcs(html) == ['https://cdn.example.com/img-16.jpg']


def test_redteam_overlong_url_skipped_safely():
    huge = 'https://cdn.example.com/' + ('a' * 5000) + '.jpg'
    html = f'<img data-src="{huge}" srcset="{huge} 1600w, https://cdn.example.com/ok.jpg 800w">'
    assert _img_srcs(html) == ['https://cdn.example.com/ok.jpg']


@pytest.mark.parametrize('bad_srcset', [
    '',
    '   ',
    ', , ,',
    'https://cdn.example.com/a.jpg w',
    'https://cdn.example.com/a.jpg x',
    'https://cdn.example.com/a.jpg 0w',
    'https://cdn.example.com/a.jpg -300w',
    'https://cdn.example.com/a.jpg 1.5w',
    'https://cdn.example.com/a.jpg 0x',
    'https://cdn.example.com/a.jpg 0.0x',
    'https://cdn.example.com/a.jpg -2x',
    'https://cdn.example.com/a.jpg nanx',
    'https://cdn.example.com/a.jpg infx',
    'https://cdn.example.com/a.jpg 1e309x',
    'https://cdn.example.com/a.jpg 800h',
    'https://cdn.example.com/a.jpg 800w 2x',
    'https://cdn.example.com/a.jpg foo',
    'https://cdn.example.com/a.jpg, https://cdn.example.com/b.jpg',
])
def test_redteam_malformed_or_empty_descriptors_fall_back_to_src(bad_srcset):
    html = f'<img srcset="{bad_srcset}" src="https://cdn.example.com/fallback.jpg">'
    assert _img_srcs(html) == ['https://cdn.example.com/fallback.jpg']

    html_no_src = f'<img srcset="{bad_srcset}">'
    assert _img_srcs(html_no_src) == []


def test_redteam_tracking_pixel_dropped_even_with_srcset_or_picture():
    html = (
        '<img width="1" height="1" srcset="https://cdn.example.com/track.gif 2x">'
        '<img width="2" height="100" data-lazy-src="https://cdn.example.com/track2.png">'
        '<picture>'
        '  <source type="image/webp" srcset="https://cdn.example.com/track3.webp 1200w">'
        '  <img width="1" height="1" src="https://cdn.example.com/pixel.png">'
        '</picture>'
    )
    assert _img_srcs(html) == []


# ---------- 2. 含逗号 CDN URL（Cloudinary / imgix / Cloudflare）规范解析 ----------


def test_cloudinary_comma_urls_in_srcset_not_truncated():
    html = (
        '<img srcset="'
        'https://res.cloudinary.com/demo/image/upload/c_fill,g_auto,w_830,h_468/v1/a.jpg 830w, '
        'https://res.cloudinary.com/demo/image/upload/c_fill,g_auto,w_1600,h_900/v1/a.jpg 1600w'
        '" src="https://res.cloudinary.com/demo/image/upload/c_fill,w_300/v1/a.jpg">'
    )
    assert _img_srcs(html) == [
        'https://res.cloudinary.com/demo/image/upload/c_fill,g_auto,w_1600,h_900/v1/a.jpg'
    ]


def test_cloudinary_comma_urls_without_space_after_separator_comma():
    html = (
        '<img srcset="'
        'https://cdn.example.com/c_fill,w_300,h_200/a.jpg 300w,'
        'https://cdn.example.com/c_fill,w_1200,h_800/a.jpg 1200w'
        '">'
    )
    assert _img_srcs(html) == ['https://cdn.example.com/c_fill,w_1200,h_800/a.jpg']


def test_cloudflare_image_resizing_and_bare_comma_url_with_2x():
    html = (
        '<img srcset="'
        'https://blog.example.com/cdn-cgi/image/width=600,quality=80,format=auto/fig.jpg, '
        'https://blog.example.com/cdn-cgi/image/width=1200,quality=85,format=auto/fig.jpg 2x'
        '">'
    )
    assert _img_srcs(html) == [
        'https://blog.example.com/cdn-cgi/image/width=1200,quality=85,format=auto/fig.jpg'
    ]

    single_bare = (
        '<img srcset="https://cdn.example.com/c_fill,w_1200,h_800/only.jpg">'
    )
    assert _img_srcs(single_bare) == ['https://cdn.example.com/c_fill,w_1200,h_800/only.jpg']


# ---------- 3. 相对路径与协议相对路径 ----------


def test_relative_and_protocol_relative_srcset_urls():
    html = (
        '<p>图表一</p>'
        '<img srcset="/assets/chart-1x.png 1x, /assets/chart.png 2x">'
        '<p>图表二</p>'
        '<img srcset="//static.example.com/fig-600.webp 600w, //static.example.com/fig.webp 1200w">'
        '<p>图表三</p>'
        '<img data-lazy-src="sub/local.jpg">'
    )
    assert _img_srcs(html, 'https://blog.example.com/posts/2026/') == [
        'https://blog.example.com/assets/chart.png',
        'https://static.example.com/fig.webp',
        'https://blog.example.com/posts/2026/sub/local.jpg',
    ]

    # 无 base_url 时，协议相对路径无 scheme，安全拒绝
    assert _img_srcs('<img srcset="//static.example.com/fig.webp 1200w">', base_url='') == []


# ---------- 4. <picture><source srcset> + <img> 不重复、MIME/扩展名过滤 ----------


def test_picture_source_picks_best_without_duplicating_inner_img():
    html = (
        '<p>开篇</p>'
        '<figure>'
        '  <picture>'
        '    <source type="image/svg+xml" srcset="https://cdn.example.com/vector.svg 1600w">'
        '    <source type="image/x-icon" srcset="https://cdn.example.com/site.ico 2x">'
        '    <source type="video/mp4" srcset="https://cdn.example.com/clip.mp4 1600w">'
        '    <source media="(max-width: 600px)" srcset="https://cdn.example.com/mobile-400.webp 400w">'
        '    <source type="image/webp" srcset="https://cdn.example.com/hero-800.webp 800w, https://cdn.example.com/hero-1600.webp 1600w">'
        '    <source type="image/jpeg" srcset="https://cdn.example.com/hero-1200.jpg 1200w">'
        '    <img src="https://cdn.example.com/low-300.jpg" alt="现场照片">'
        '  </picture>'
        '  <figcaption>图注说明</figcaption>'
        '</figure>'
        '<p>结尾</p>'
    )
    blocks = html_blocks(html, BASE_URL)
    img_blocks = [b for b in blocks if b['type'] == 'img']
    assert len(img_blocks) == 1
    assert img_blocks[0] == {
        'type': 'img',
        'src': 'https://cdn.example.com/hero-1600.webp',
        'alt': '现场照片',
    }
    assert [b['type'] for b in blocks] == ['p', 'img', 'p', 'p']


def test_picture_rejects_svg_and_ico_urls_even_without_type_attr():
    html = (
        '<picture>'
        '  <source srcset="https://cdn.example.com/logo.svg?v=1 1600w">'
        '  <source srcset="https://cdn.example.com/favicon.ICO 2x">'
        '  <img src="https://cdn.example.com/real-fallback.jpg">'
        '</picture>'
    )
    assert _img_srcs(html) == ['https://cdn.example.com/real-fallback.jpg']


def test_picture_supports_data_srcset_orphan_source_and_nested_containers():
    html = (
        '<picture>'
        '  <source data-srcset="https://cdn.example.com/lazy-pic-1200.webp 1200w">'
        '  <noscript><img src="https://cdn.example.com/noscript-dup.jpg"></noscript>'
        '  <img src="data:image/svg+xml;base64,PHN2Zz4=" alt="懒加载">'
        '</picture>'
        '<picture>'
        '  <source srcset="https://cdn.example.com/orphan-only.jpg 900w">'
        '</picture>'
        '<blockquote>'
        '  <p>引用文字</p>'
        '  <picture>'
        '    <source srcset="https://cdn.example.com/in-quote-1000.jpg 1000w">'
        '    <img src="https://cdn.example.com/in-quote-200.jpg">'
        '  </picture>'
        '</blockquote>'
    )
    assert _img_srcs(html) == [
        'https://cdn.example.com/lazy-pic-1200.webp',
        'https://cdn.example.com/orphan-only.jpg',
        'https://cdn.example.com/in-quote-1000.jpg',
    ]


def test_picture_with_two_single_bare_sources_picks_first_in_dom_order():
    html = (
        '<picture>'
        '  <source type="image/webp" srcset="https://cdn.example.com/pic.webp">'
        '  <source type="image/jpeg" srcset="https://cdn.example.com/pic.jpg">'
        '  <img src="https://cdn.example.com/fallback.jpg">'
        '</picture>'
    )
    assert _img_srcs(html) == ['https://cdn.example.com/pic.webp']


# ---------- 5. 宽度上限（4000w）与倍率描述符 ----------


def test_width_cap_prefers_largest_at_or_below_4000w():
    html = (
        '<img srcset="'
        'https://cdn.example.com/a-800.jpg 800w, '
        'https://cdn.example.com/a-1600.jpg 1600w, '
        'https://cdn.example.com/a-6000.jpg 6000w'
        '">'
    )
    assert _img_srcs(html) == ['https://cdn.example.com/a-1600.jpg']

    # 边界：4000w 合法，4001w 超限
    exact = (
        '<img srcset="'
        'https://cdn.example.com/a-4000.jpg 4000w, '
        'https://cdn.example.com/a-4001.jpg 4001w'
        '">'
    )
    assert _img_srcs(exact) == ['https://cdn.example.com/a-4000.jpg']

    # 若全部超过 4000w，选最小超限者（避免拉 8K）
    all_over = (
        '<img srcset="'
        'https://cdn.example.com/a-8000.jpg 8000w, '
        'https://cdn.example.com/a-5000.jpg 5000w'
        '">'
    )
    assert _img_srcs(all_over) == ['https://cdn.example.com/a-5000.jpg']


def test_density_descriptors_and_implicit_1x_fallback():
    html = '<img srcset="https://cdn.example.com/a-1x.png 1x, https://cdn.example.com/a-15x.png 1.5x, https://cdn.example.com/a-2x.png 2x">'
    assert _img_srcs(html) == ['https://cdn.example.com/a-2x.png']

    implicit_wins = '<img srcset="https://cdn.example.com/low.png 0.5x, https://cdn.example.com/std.png">'
    assert _img_srcs(implicit_wins) == ['https://cdn.example.com/std.png']


# ---------- 6. 完整优先级保护（微信公众号 data-src 最高优 + 契约校验） ----------


def test_priority_order_data_src_always_first_for_wechat_and_weread():
    html = (
        '<picture>'
        '  <source srcset="https://cdn.example.com/pic-source.jpg 1600w">'
        '  <img class="rich_pages wxw-img" data-w="1080" data-ratio="0.5" '
        '       data-src="https://mmbiz.qpic.cn/mmbiz_jpg/real_wx/640?wx_fmt=jpeg" '
        '       data-actualsrc="https://cdn.example.com/actual.jpg" '
        '       data-original="https://cdn.example.com/orig.jpg" '
        '       data-lazy-src="https://cdn.example.com/lazy.jpg" '
        '       data-srcset="https://cdn.example.com/data-srcset.jpg 1200w" '
        '       srcset="https://cdn.example.com/srcset.jpg 1200w" '
        '       src="https://cdn.example.com/src.jpg">'
        '</picture>'
    )
    blocks = html_blocks(html, 'https://mp.weixin.qq.com/s/demo')
    assert blocks == [{
        'type': 'img',
        'src': 'https://mmbiz.qpic.cn/mmbiz_jpg/real_wx/640?wx_fmt=jpeg',
        'width': 1080,
        'height': 540,
    }]


def test_full_lazy_attribute_priority_chain():
    # data-actualsrc > data-original > data-lazy-src > data-srcset > srcset > picture > src
    assert _img_srcs(
        '<img data-actualsrc="https://cdn.example.com/1-actual.jpg" '
        'data-original="https://cdn.example.com/2-orig.jpg" '
        'data-lazy-src="https://cdn.example.com/3-lazy.jpg" '
        'data-srcset="https://cdn.example.com/4-dsrcset.jpg 1200w" '
        'srcset="https://cdn.example.com/5-srcset.jpg 1200w" '
        'src="https://cdn.example.com/6-src.jpg">'
    ) == ['https://cdn.example.com/1-actual.jpg']

    assert _img_srcs(
        '<img data-original="https://cdn.example.com/2-orig.jpg" '
        'data-lazy-src="https://cdn.example.com/3-lazy.jpg" '
        'src="https://cdn.example.com/6-src.jpg">'
    ) == ['https://cdn.example.com/2-orig.jpg']

    assert _img_srcs(
        '<img data-lazy-src="https://cdn.example.com/3-lazy.jpg" '
        'data-srcset="https://cdn.example.com/4-dsrcset.jpg 1200w" '
        'src="https://cdn.example.com/6-src.jpg">'
    ) == ['https://cdn.example.com/3-lazy.jpg']

    assert _img_srcs(
        '<img data-srcset="https://cdn.example.com/4-dsrcset.jpg 1200w" '
        'srcset="https://cdn.example.com/5-srcset.jpg 1600w" '
        'src="https://cdn.example.com/6-src.jpg">'
    ) == ['https://cdn.example.com/4-dsrcset.jpg']

    assert _img_srcs(
        '<picture>'
        '  <source srcset="https://cdn.example.com/pic.jpg 1600w">'
        '  <img srcset="https://cdn.example.com/5-srcset.jpg 1200w" src="https://cdn.example.com/6-src.jpg">'
        '</picture>'
    ) == ['https://cdn.example.com/5-srcset.jpg']


def test_picture_source_cap_and_direct_img_block_call():
    sources = ''.join(
        f'<source type="image/webp" srcset="https://cdn.example.com/p-{i}.webp {i * 100}w">'
        for i in range(1, 25)
    )
    html = f'<picture>{sources}<img src="https://cdn.example.com/fallback.jpg"></picture>'
    # 最多检查前 16 个 <source>（100w..1600w）
    assert _img_srcs(html) == ['https://cdn.example.com/p-16.webp']

    # 直接调用 _img_block(img, base_url) 也能识别父级 <picture><source>
    soup = BeautifulSoup(
        '<picture><source srcset="https://cdn.example.com/hi.webp 1200w">'
        '<img src="https://cdn.example.com/lo.jpg" alt="直调"></picture>',
        'html.parser',
    )
    assert _img_block(soup.find('img'), BASE_URL) == {
        'type': 'img',
        'src': 'https://cdn.example.com/hi.webp',
        'alt': '直调',
    }


def test_picture_inside_heading_and_list_no_duplicate():
    html = (
        '<h2>标题<picture><source srcset="https://cdn.example.com/h2-hi.jpg 1200w">'
        '<img src="https://cdn.example.com/h2-lo.jpg"></picture></h2>'
        '<ul><li>列表项<picture><source srcset="https://cdn.example.com/li-hi.jpg 1200w">'
        '<img src="https://cdn.example.com/li-lo.jpg"></picture></li></ul>'
    )
    assert _img_srcs(html) == [
        'https://cdn.example.com/h2-hi.jpg',
        'https://cdn.example.com/li-hi.jpg',
    ]


def test_extracted_blocks_pass_contract_schema():
    html = (
        '<p>第一段正文。</p>'
        '<picture>'
        '  <source type="image/webp" srcset="https://res.cloudinary.com/demo/c_fill,w_1200,h_675/v1/a.webp 1200w">'
        '  <img src="data:image/svg+xml;base64,PHN2Zz4=" alt="图一">'
        '</picture>'
        '<p>第二段正文。</p>'
        '<img data-lazy-src="/assets/fig2.png" alt="图二">'
    )
    blocks = html_blocks(html, BASE_URL)
    first_ch = load_channels()['channels'][0]
    first_src = first_ch['sources'][0]
    item = {
        'id': f'{first_src["id"]}:1',
        'kind': 'news',
        'channel': first_ch['slug'],
        'source_id': first_src['id'],
        'source_name': first_src['name'],
        'title': '多图测试',
        'summary': '第一段正文。',
        'url': BASE_URL,
        'published_at': '2026-12-19T12:00:00+08:00',
        'lang': 'zh',
        'blocks': blocks,
    }
    assert validate_item(item) == []
    assert [b['src'] for b in blocks if b['type'] == 'img'] == [
        'https://res.cloudinary.com/demo/c_fill,w_1200,h_675/v1/a.webp',
        'https://news.example.com/assets/fig2.png',
    ]

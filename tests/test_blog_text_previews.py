"""Offline tests for the four summary-only subscriptions."""
import unittest
from datetime import datetime
from unittest.mock import patch
from xml.sax.saxutils import escape

from rebang.bloggers import run
from rebang.bloggers.feed import feed_posts
from rebang.chinese_news import site_item
from rebang.contract import load_bloggers, validate_item

NOW = datetime.fromisoformat('2026-12-13T00:00:00+08:00')
IDS = ('codingnow', '1q43', 'biaodianfu', 'sean-goedecke')
MEDIA = '<figure><img src="https://example.org/i.jpg"/><figcaption>图片说明</figcaption></figure>'


def rss(link, summary, title='测试标题', body='仅正文可见'):
    return f"""<rss xmlns:c="http://purl.org/rss/1.0/modules/content/">
    <channel><item><title>{title}</title><link>{escape(link)}</link>
    <pubDate>Fri, 11 Dec 2026 08:00:00 GMT</pubDate>
    <description><![CDATA[{summary}]]></description>
    <c:encoded><![CDATA[{body}{MEDIA}]]></c:encoded>
    <enclosure type="image/jpeg" url="https://example.org/file.jpg"/>
    </item></channel></rss>"""


class TextPreviews(unittest.TestCase):
    def setUp(self):
        self.blog = next(p for p in load_bloggers()['platforms'] if p['id'] == 'blog')
        self.accounts = {a['handle']: a for a in self.blog['accounts']}

    def posts(self, handle, xml):
        return feed_posts(xml, self.blog, self.accounts[handle], NOW.isoformat())

    def check_plain(self, post):
        self.assertEqual(validate_item(post), [])
        public = site_item(post)
        for row in (post, public):
            self.assertFalse(row['body'])
            self.assertFalse(row.get('blocks'))
            self.assertNotIn('image', row)
            self.assertNotIn('media', row['blogger'])
        return public

    def test_rss_base_and_query(self):
        xml = rss('../post?x=1&y=%2F#read', '正常摘要' + MEDIA)
        xml = xml.replace('<rss ', '<rss xml:base="https://example.org/root/" ')
        xml = xml.replace('<channel><item>', '<channel xml:base="x/"><item xml:base="y/">')
        xml = xml.replace('<link>', '<link xml:base="z/">')
        public = self.check_plain(self.posts('1q43', xml)[0])
        self.assertEqual(public['url'], 'https://example.org/root/x/y/post?x=1&y=%2F#read')
        self.assertEqual(public['summary'], '正常摘要')

    def test_atom_alternate_and_xhtml(self):
        xml = f"""<feed xmlns="http://www.w3.org/2005/Atom" xml:base="https://example.org/a/">
        <entry xml:base="../b/"><title>标题</title><updated>{NOW.isoformat()}</updated>
        <link rel="self" href="wrong"/><link rel="alternate" xml:base="c/" href="post?q=1&amp;k=2"/>
        <summary type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml">
        <p>保留这段</p>{MEDIA}<p>还有这段</p></div></summary><content>正文</content></entry></feed>"""
        public = self.check_plain(self.posts('codingnow', xml)[0])
        self.assertEqual(public['url'], 'https://example.org/b/c/post?q=1&k=2')
        self.assertEqual(public['summary'], '保留这段 还有这段')

    def test_absolute_and_feed_relative(self):
        for handle in IDS:
            account = self.accounts[handle]
            self.assertEqual(account['preview_policy'], 'feed_summary')
            for link, expected in [('https://else.example.org/a?x=1&x=2', 'https://else.example.org/a?x=1&x=2'),
                                   ('post', account['feed'].rsplit('/', 1)[0] + '/post')]:
                with self.subTest(handle=handle, link=link):
                    post = self.posts(handle, rss(link, '摘要。'))[0]
                    self.assertEqual(self.check_plain(post)['url'], expected)

    def test_invalid_links(self):
        for link in ('', '#only', 'javascript:alert(1)', 'https://[bad', '//', 'a b', 'bad%xx', 'https://host:0/'):
            with self.subTest(link=link):
                self.assertFalse(self.posts('1q43', rss(link, '摘要。')))

    def test_no_fallback_or_attachment(self):
        for summary in ('', MEDIA, '<div class="wp-caption-text">图注</div>'):
            post = self.posts('biaodianfu', rss('/x', summary, body='订阅后阅读付费正文'))[0]
            self.assertEqual(self.check_plain(post)['summary'], '')

    def test_only_sanitized_text_sent(self):
        account = self.accounts['sean-goedecke']
        cfg = {'platforms': [dict(self.blog, accounts=[account])]}
        dictionary = {'Field study update': '实地研究进展', 'Another research note': '另一篇研究札记',
                      'First clean summary.': '第一条干净摘要。', 'Second clean summary.': '第二条干净摘要。'}

        class Translator:
            def save(self):
                pass

            def translate_detailed(self, texts, lang, kinds):
                self.calls.extend(zip(kinds, texts))
                if self.missing in kinds:
                    return None
                return [dictionary[t] for t in texts], 'fixture'

        tr = Translator()
        with patch.object(run, 'load_bloggers', return_value=cfg):
            for title, summary in zip(list(dictionary)[:2], list(dictionary)[2:]):
                for tr.missing in (None, 'title', 'summary'):
                    tr.calls = []
                    xml = rss('/notes', summary + MEDIA, title)
                    [post] = run.run(['blog'], http=lambda url: xml, now=NOW,
                                     opts=run.Options(translator=tr))['items']
                    self.assertEqual(tr.calls, [('title', title), ('summary', summary)])
                    if tr.missing:
                        self.assertIsNone(site_item(post))
                    else:
                        public = self.check_plain(post)
                        self.assertEqual((public['title'], public['summary']), (dictionary[title], dictionary[summary]))

    def test_legacy_summary_and_apod(self):
        for handle in ('prusa-blog', 'nasa-apod'):
            post = self.posts(handle, rss('https://example.org/x', '摘要' + MEDIA))[0]
            self.assertTrue(post['blogger']['media'])
            self.assertEqual(post['image']['url'], 'https://example.org/file.jpg')

    def test_mixed_case_schemes(self):
        suffix = '://fixture.invalid/Path?q=a&q=b%2Fc#part'
        for scheme in ('HtTpS', 'HTTP', 'JaVaScript', 'ftp'):
            link = scheme + suffix
            atom = f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
            <title>标题</title><updated>{NOW.isoformat()}</updated>
            <link href="{escape(link)}"/></entry></feed>"""
            for handle, xml in [('codingnow', atom), ('1q43', rss(link, '摘要'))]:
                with self.subTest(handle=handle, scheme=scheme):
                    posts = self.posts(handle, xml)
                    if scheme in ('HtTpS', 'HTTP'):
                        self.assertEqual(self.check_plain(posts[0])['url'], scheme.lower() + suffix)
                    else:
                        self.assertFalse(posts)

    def test_atom_summary_type(self):
        text = '文中比较 Map<String, Value> 和 List<Result>，还有 <b>字面标签</b> & 示例。'
        for attr, value, expected in [('', text, text), (' type="text"', text, text),
                                      (' type="html"', '摘要' + MEDIA, '摘要')]:
            with self.subTest(attr=attr):
                xml = f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
                <title>标题</title><updated>{NOW.isoformat()}</updated><link href="/post"/>
                <summary{attr}>{escape(value)}</summary></entry></feed>"""
                [post] = self.posts('codingnow', xml)
                self.assertEqual(self.check_plain(post)['summary'], expected)

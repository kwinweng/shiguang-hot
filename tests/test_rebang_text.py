import unittest

from rebang.text import clip, flatten


class TextTest(unittest.TestCase):
    def test_flatten(self):
        self.assertEqual(flatten('  a\n\t b  '), 'a b')
        self.assertEqual(flatten(None), '')
        with self.assertRaises(TypeError):
            flatten(12)

    def test_callers_keep_distinct_nonstring_rules(self):
        from rebang.bloggers.common import summary_of
        from rebang.site.dedup import norm_title

        with self.assertRaises(TypeError):
            summary_of(12)
        self.assertEqual(norm_title(12), '12')

    def test_clip(self):
        self.assertEqual(clip('abc', 3), 'abc')
        self.assertEqual(clip('ab cd', 3), 'ab…')
        self.assertEqual(clip(None, 3), '')


if __name__ == '__main__':
    unittest.main()

"""Retirement is an explicit disposition, not absence from a rebuilt index."""
import json
import unittest

from rebang.site.legacy_bbc import resolution


class LegacyBbcResolutionTest(unittest.TestCase):
    def test_verified_aliases_are_never_retired_when_replacement_disappears(self):
        paths = ('ckp80jyz6dl8o', 'cm15ekqvlezeo', 'cm5y10yydln3o', 'cvwy08g70ldko')
        retired = 'bbc-world:https://www.bbc.co.uk/news/articles/c8wy5p4gdnwvo#0'
        for path in paths:
            with self.subTest(path=path):
                url = f'https://www.bbc.co.uk/news/articles/{path}'
                old_id = f'bbc-world:{url}#0'
                new_id = f'bbc-world:{url}#1'
                other = {'other:1': 'meta.json'}
                row = {'source_id': 'bbc-world', 'id': new_id, 'url': url}
                for rows, index, expected in (
                    ([row], {**other, new_id: 'meta.json'}, {'article': new_id}),
                    ([row], other, None),
                    ([], other, None),
                    ([row], {**other, old_id: 'meta.json', new_id: 'meta.json'}, None),
                ):
                    decisions = resolution(rows, index, json.dumps(index).encode())['decisions']
                    self.assertEqual(decisions.get(old_id), expected)
                    self.assertEqual(decisions[retired], {'retired': retired.removeprefix('bbc-world:').rsplit('#', 1)[0]})

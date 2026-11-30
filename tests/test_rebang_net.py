import subprocess
import unittest
from unittest.mock import patch

from rebang import net


def _done(code=0, out=b''):
    return subprocess.CompletedProcess([], code, out, b'')


class CurlGetTest(unittest.TestCase):
    def test_args_and_body(self):
        with patch('rebang.net.subprocess.run', return_value=_done(out=b'img')) as run:
            self.assertEqual(net.curl_get('https://x/a.jpg', referer='https://weibo.com/'), b'img')
        self.assertEqual(run.call_args.args[0], ['curl', '-sL', '--fail', '-m', '25', '-A', 'Mozilla/5.0',
                                                 '-e', 'https://weibo.com/', 'https://x/a.jpg'])
        self.assertEqual(run.call_args.kwargs, {'capture_output': True, 'text': False})

    def test_no_referer_no_cookie(self):
        with patch('rebang.net.subprocess.run', return_value=_done(out='<p>')) as run:
            self.assertEqual(net.curl_get('https://t.me/x', text=True), '<p>')
        args = run.call_args.args[0]
        self.assertNotIn('-e', args)
        self.assertFalse(any(a in args for a in ('-b', '--cookie', '-H', '-K')))

    def test_failures(self):
        for result, text in ((_done(22, b'x'), False), (_done(0, b''), False), (_done(0, ' \n'), True)):
            with patch('rebang.net.subprocess.run', return_value=result):
                with self.assertRaises(RuntimeError):
                    net.curl_get('https://x', text=text)
        # 二进制只判空，不 strip（和改造前的图片下载一致）
        with patch('rebang.net.subprocess.run', return_value=_done(0, b' ')):
            self.assertEqual(net.curl_get('https://x'), b' ')


if __name__ == '__main__':
    unittest.main()

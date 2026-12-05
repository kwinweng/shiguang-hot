"""Synthetic comparison: python -m tests.rebang_b2_preview MAIN_COMMIT EVIDENCE_DIR."""
import json
import shutil
import subprocess
import sys
import tempfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from rebang.site import builder
from tests.rebang_site_testdata import NOW, envelope

ROOT = Path(__file__).resolve().parents[1]
TITLE = '这是一条需要完整展开才能阅读的长标题，' * 4 + '最后几个字也必须可见。'
ORIGIN = 'https://example.invalid'


def post(n, platform='x', **fields):
    b = dict(platform=platform, handle='fixture', display_name='样例博主')
    return dict(dict(id=f'{platform}:{n}', kind='post', title='', summary='合成样例正文。',
                     body='合成样例正文。', source_id=platform, source_name='样例博主', lang='zh',
                     published_at=NOW.isoformat(), url=f'{ORIGIN}/post/{n}'),
                blogger=dict(b, **fields.pop('blogger', {})), **fields)


def build_fixture(root, baseline):
    inbox = root / 'in'
    inbox.mkdir()
    quote = dict(handle='original', display_name='原帖作者', text='合成引用', url=f'{ORIGIN}/original')
    comments = [dict(handle='reader', text='Original comment', text_zh='已保存的热评译文', like=8)]
    metrics = dict(reply=31, like=42, repost=53, view=64, bookmark=75, quote=86)
    asset = 'https://fixture.invalid/'
    thumb = asset + 'fixture.svg'
    posts = [
        post(1, 'weibo', title='转发微博', blogger=dict(quote=quote, metrics=metrics)),
        post(2, title=TITLE, blogger=dict(metrics=metrics, media=[dict(type='image', url=thumb)])),
        post(3, title='合成视频缩略图', blogger=dict(media=[dict(type='video', url=thumb, preview_url=thumb)])),
        post(4, title='这条没有原帖时间'),
        post(5, title='Original post', lang='en', translated=True,
             translation=dict(title='合成转发译文', body='已保存的正文译文', summary='合成摘要', label='机器翻译', engine='fixture'),
             blogger=dict(quote=dict(quote, kind='repost'), comments=comments, metrics=metrics,
                          media=[dict(type='video', url=asset + 'fixture.webm', preview_url=thumb)])),
        post(6, title='带话引用', blogger=dict(quote=dict(quote, kind='quote'), comments=comments, metrics=metrics)),
        post(7, 'weibo', title='同平台另一个博主的帖子', blogger=dict(handle='other', display_name='另一位博主')),
    ]
    (inbox / 'bloggers.json').write_text(json.dumps(envelope(posts, 'bloggers')), encoding='utf-8')
    current = root / 'current'
    accounts = [dict(handle='fixture', name='样例博主')]
    platforms = {'platforms': [dict(id='x', name='X', accounts=accounts),
                              dict(id='weibo', name='微博', accounts=accounts + [dict(handle='other', name='另一位博主')]),
                              dict(id='youtube', name='YouTube', accounts=accounts)]}
    with (patch.object(builder, '_run_archive', return_value=None),
          patch.object(builder.schema, 'load_bloggers', return_value=platforms)):
        builder.build(current, inbox, now=NOW, hot_archive_dir=root / 'hot')

    # Represent older public bundles that bypass today's input schema. Change only synthetic output.
    paths = list((current / 'data' / 'blogger').rglob('*.json')) + [current / 'data' / 'bloggers.json']
    for path in paths:
        data = json.loads(path.read_text(encoding='utf-8').replace(asset, '/'))
        for item in data.get('items', []):
            if item['id'] == 'x:3':
                item['blogger']['media'][0].pop('url')
            elif item['id'] == 'x:4':
                item['published_at'] = None
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    # The video track is generated, never downloaded.
    (root / 'fixture.svg').write_text('''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 280">
      <path fill="#c6dce6" d="M0 0h640v280H0z"/><circle cx="490" cy="70" r="30" fill="#f6e9c5"/>
      <path fill="#86a9af" d="M0 240l180-130 140 70L480 90l160 130v60H0z"/>
      <path fill="#3f6370" d="M0 270l160-85 180 35 110-60 190 100v20H0z"/></svg>''', encoding='utf-8')
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise RuntimeError('ffmpeg is required to generate the synthetic video fixture')
    subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
                    'color=c=teal:s=160x90:r=12:d=2', '-c:v', 'libvpx', str(root / 'fixture.webm')], check=True)
    old = root / 'main'
    shutil.copytree(current, old)
    for path in ('lib.js', 'app.js', 'app.css'):
        (old / path).write_bytes(subprocess.check_output(['git', '-C', ROOT, 'show', f'{baseline}:web-v11/{path}']))


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


def main():
    baseline, dest = sys.argv[1:]
    evidence = Path(dest).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).with_suffix('.ego.js').read_text(encoding='utf-8')
    with tempfile.TemporaryDirectory() as tmp:
        build_fixture(Path(tmp), baseline)
        with ThreadingHTTPServer(('127.0.0.1', 0), partial(QuietHandler, directory=tmp)) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            config = json.dumps(dict(url=f'http://127.0.0.1:{server.server_port}', evidence=str(evidence), title=TITLE))
            try:
                return subprocess.run(['ego-browser', 'nodejs'], input=f'const config = {config};\n{script}',
                                      text=True, timeout=180).returncode
            finally:
                server.shutdown()
                thread.join()


if __name__ == '__main__':
    sys.exit(main())

"""python3 -m rebang.bloggers --out var/rebang/in/bloggers.json [--platform blog,x] [--weibo-cookie-file PATH]

默认联网（只读、低频）抓博客与 Wechat2RSS；X 读 --x-dump 目录（公开 X 读取工具的原始响应）。
登录类平台没配置时输出 not_configured，不报错、不编数据。
"""
import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

from rebang.contract.schema import validate_items_envelope
from rebang.translate import Translator

from . import weread as weread_mod
from . import weibo as weibo_mod
from .run import ALL_PLATFORMS, Options, load_previous, run, write_atomic

ROOT = Path(__file__).resolve().parents[2]


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python3 -m rebang.bloggers')
    ap.add_argument('--out', default=str(ROOT / 'var/rebang/in/bloggers.json'))
    ap.add_argument('--platform', default=','.join(ALL_PLATFORMS), help='逗号分隔：' + ','.join(ALL_PLATFORMS))
    x_input = ap.add_mutually_exclusive_group()
    x_input.add_argument('--x-dump', help='X 旧版原始响应目录或单个文件')
    x_input.add_argument('--x-inbox', help='X 每小时本地帖子包目录')
    ap.add_argument('--jike-rsshub', default=os.environ.get('REBANG_JIKE_RSSHUB'), help='即刻 RSSHub 根地址，逗号分隔可写多个；不写用 bloggers.json 的公共实例清单')
    ap.add_argument('--weibo-cookie-file', default=os.environ.get('REBANG_WEIBO_COOKIE', str(weibo_mod.DEFAULT_COOKIE)),
                    help='仓库外 Cookie 文件（默认 ~/.config/rebang/weibo-cookie.txt；只在请求时读进内存，不打印）')
    ap.add_argument('--weibo-output', default=os.environ.get('REBANG_WEIBO_OUTPUT', str(weibo_mod.DEFAULT_OUTPUT)),
                    help='微博长文缓存与原始回包目录（默认 var/rebang/weibo-crawler/，不含 Cookie）')
    ap.add_argument('--weread-session', default=os.environ.get('REBANG_WEREAD_SESSION', str(weread_mod.DEFAULT_SESSION)),
                    help='微信读书会话文件（python3 -m rebang.bloggers.weread login 扫码后写入，仓库外、0600）；不存在或显式置空 → 5 个公众号 not_configured')
    ap.add_argument('--limit', type=int, default=10, help='每个账号最多条数')
    ap.add_argument('--pause', type=float, default=1.0, help='同平台账号之间的间隔秒数')
    ap.add_argument('--translate-engine', default=None, help='none|cache|openai-compatible（默认读 REBANG_TRANSLATE_ENGINE，否则 cache）')
    ap.add_argument('--no-media', action='store_true', help='不下载公众号正文图片、微博图片到本地（默认下载，见 rebang/bloggers/media.py）')
    args = ap.parse_args(argv)
    platforms = tuple(p.strip() for p in args.platform.split(',') if p.strip())
    unknown = set(platforms) - set(ALL_PLATFORMS)
    if unknown:
        ap.error('未知平台：' + ','.join(sorted(unknown)))
    inbox = args.x_inbox or (os.environ.get('REBANG_X_INBOX') if args.x_dump is None else None)
    inbox_internal_only = (
        (args.x_inbox is None and args.x_dump is None and bool(os.environ.get('REBANG_X_INBOX')))
        or os.environ.get('REBANG_X_INBOX_INTERNAL_ONLY') == '1'
    )
    legacy = args.x_dump if args.x_dump is not None else os.environ.get('REBANG_X_DUMP', str(ROOT / 'var/rebang/x-dump'))
    opts = Options(x_dump=legacy, x_inbox=inbox, x_inbox_internal_only=inbox_internal_only,
                   jike_rsshub=args.jike_rsshub, weibo_cookie_file=args.weibo_cookie_file,
                   weibo_output=args.weibo_output, limit=args.limit, pause=args.pause,
                   translator=Translator(engine=args.translate_engine))
    opts.localize_media = not args.no_media
    opts.weread_session = args.weread_session
    envelope = run(platforms, previous=load_previous(args.out), opts=opts)
    errors = validate_items_envelope(envelope)
    if errors:
        print(json.dumps({'ok': False, 'errors': errors[:20]}, ensure_ascii=False, indent=1))
        return 2
    write_atomic(args.out, envelope)
    count = Counter(i['blogger']['platform'] for i in envelope['items'])
    translated = sum(1 for i in envelope['items'] if i.get('translated'))
    foreign = sum(1 for i in envelope['items'] if not i['lang'].startswith('zh'))
    print(json.dumps({
        'ok': True, 'out': args.out, 'items': len(envelope['items']),
        'translated': f'{translated}/{foreign}',
        'wechat_media': getattr(opts, 'media_stats', None),
        'weibo_media': getattr(opts, 'weibo_media_stats', None),
        'platforms': [{'id': p['id'], 'status': p['status'], 'items': count.get(p['id'], 0),
                       'accounts': {a['handle']: a['status'] + (f"({a['error']})" if a.get('error') else '') for a in p['accounts']}}
                      for p in envelope['platforms']],
    }, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())

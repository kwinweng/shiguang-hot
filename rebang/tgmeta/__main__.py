"""python3 -m rebang.tgmeta [--store var/rebang/cache/tgmeta.json] [--channels a,b] [--fixtures DIR]

抓 bloggers.json 中电报平台全部 19 个 TG 频道的公开页面（只读，不登录），更新头像/简介/表情回应/浏览数/引用/转发/公开评论缓存。
"""
import argparse
import json
import sys
from pathlib import Path

from rebang.contract import telegram_accounts

from . import DEFAULT_STORE, load_store, localize_avatars, refresh, save_store


def tg_handles():
    return [account['handle'] for account in telegram_accounts()]


def main(argv=None):
    p = argparse.ArgumentParser(prog='python3 -m rebang.tgmeta')
    p.add_argument('--store', default=str(DEFAULT_STORE))
    p.add_argument('--channels', default='')
    p.add_argument('--fixtures', help='离线：目录下 <频道>.html 当作 t.me/s 第一页，不联网')
    a = p.parse_args(argv)
    chans = [c for c in a.channels.split(',') if c] or tg_handles()
    get = None
    if a.fixtures:
        root = Path(a.fixtures)

        def get(url):   # noqa: E306
            name = url.split('/s/')[-1].split('?')[0] if '/s/' in url else '__none__'
            path = root / f'{name}.html'
            if '?before=' in url or not path.is_file():
                return '<html></html>'
            return path.read_text(encoding='utf-8')
    store = load_store(a.store)
    store, stats = refresh(chans, store=store, **({'get': get, 'sleep': 0} if get else {}), log=lambda s: print(s, file=sys.stderr))
    if not a.fixtures:
        try:
            stats['avatars'] = localize_avatars(store)
        except Exception as ex:  # 头像下载异常不中断 tgmeta 刷新
            stats['errors']['avatars'] = type(ex).__name__
    save_store(store, a.store)
    print(json.dumps({'store': a.store, 'channels': len(chans), **stats}, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())

"""Telegram 19 频道博主归属配置与旧快照兼容转换。"""
from rebang.contract import telegram_accounts


def sources():
    """返回 {handle: source_cfg}，覆盖 bloggers.json 中电报平台的全部 19 个频道。"""
    out = {}
    for account in telegram_accounts():
        handle = account['handle']
        out[handle] = {
            'id': handle,
            'handle': handle,
            'name': account['name'],
            'home': account.get('home') or f'https://t.me/{handle}',
            'type': 'telegram',
        }
    return out


def is_telegram_source(source_id):
    return source_id in sources()


def as_post(item, source=None):
    """将旧版 kind=news 的 TG 条目（过渡期快照或历史测试样本）转为标准电报博主 post。"""
    if not isinstance(item, dict):
        return item
    if source is None:
        source = sources().get(item.get('source_id'))
    if source is None:
        return item
    existing = item.get('blogger') if isinstance(item.get('blogger'), dict) else {}
    blogger = {
        'platform': 'telegram',
        'handle': source['handle'],
        'display_name': existing.get('display_name') or source['name'],
        'avatar': existing.get('avatar'),
    }
    for key in ('avatar_local', 'bio', 'bio_zh'):
        if key in existing and existing[key] is not None:
            blogger[key] = existing[key]
    out = {key: value for key, value in item.items() if key != 'body_status'}
    out.update(kind='post', channel=None, blogger=blogger)
    return out

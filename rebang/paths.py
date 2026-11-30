"""v11 的仓库根解析和公共相对路径。

默认文件由各模块用自身位置拼出；这里不缓存已解析的根。
登录态文件（微博 Cookie、微信读书会话）不在仓库里，由 ``bloggers.weibo`` / ``bloggers.weread`` 按本机家目录定。
"""
from pathlib import Path


def repo_root(module_file):
    """以位于 ``rebang/<子包>/`` 的调用模块为锚点，按调用时的软链接解析仓库根。"""
    return Path(module_file).resolve().parents[2]


VAR = Path('var') / 'rebang'
IN = VAR / 'in'                                   # 各采集器的输出，建站的输入
CACHE = VAR / 'cache'
ARCHIVE = VAR / 'archive'                         # 按日归档、搜索索引
HOTSEARCH_ARCHIVE = VAR / 'hotsearch-archive'
MEDIA = VAR / 'media'                             # 博主图片的本地副本
WEIBO_CRAWLER = VAR / 'weibo-crawler'
X_DUMP = VAR / 'x-dump'

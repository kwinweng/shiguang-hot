"""生成拾光资讯 D 方案用的阿里妈妈数黑体子集（woff2）。

只打包 docs/DESIGN.md 第 3 节列出的字：页面标题、空状态标题、搜索页分区标题、数字 0–9 和「月周一二三四五六日」。
字表同时写进 web-v11/lib.js 的 SHUHEI_CHARS，网页据此判断标题能不能整段用数黑体。

字体源文件 AlimamaShuHeiTi-Bold.woff2 在设计侧，不进仓库，用参数传入。
用法（需要 fonttools 和 brotli，只在换字表时跑一次）：
    uv run --python 3.11 --with fonttools --with brotli python tools/build_shuhei_subset.py /path/to/AlimamaShuHeiTi-Bold.woff2
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'web-v11/fonts/shuhei.woff2'
LIB = ROOT / 'web-v11/lib.js'
MAX_BYTES = 40 * 1024

PAGE_TITLES = ('拾光资讯', '博主', '每日简报', '热搜', '收藏', '来源健康')
EMPTY_TITLES = ('还没有收藏', '没找到相关内容', '网络断开了', '没加载出来')
SECTION_TITLES = ('最近搜过', '找到条')
DIGITS_AND_DATES = '0123456789月周一二三四五六日'


def charset() -> str:
    chars = set(''.join(PAGE_TITLES + EMPTY_TITLES + SECTION_TITLES) + DIGITS_AND_DATES)
    return ''.join(sorted(chars))


def lib_charset() -> str:
    m = re.search(r"const SHUHEI_CHARS = '([^']*)';", LIB.read_text(encoding='utf-8'))
    return m.group(1) if m else ''


def main() -> int:
    from fontTools import subset

    chars = charset()
    if lib_charset() != chars:
        print(f'web-v11/lib.js 的 SHUHEI_CHARS 要改成：{chars}', file=sys.stderr)
        return 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    options = subset.Options()
    options.flavor = 'woff2'
    options.layout_features = ['kern', 'tnum']
    options.name_IDs = [0, 1, 2, 3, 4, 5, 6]
    options.notdef_outline = True
    options.hinting = False
    if len(sys.argv) != 2:
        print('用法：build_shuhei_subset.py <AlimamaShuHeiTi-Bold.woff2>', file=sys.stderr)
        return 2
    font = subset.load_font(sys.argv[1], options)
    sub = subset.Subsetter(options)
    sub.populate(text=chars)
    sub.subset(font)
    subset.save_font(font, str(OUT), options)
    size = OUT.stat().st_size
    print(f'{OUT.relative_to(ROOT)}：{len(chars)} 个字，{size} 字节')
    return 0 if size <= MAX_BYTES else 1


if __name__ == '__main__':
    sys.exit(main())

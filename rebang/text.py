"""纯文本小工具：合并空白、按字数截断加省略号。只依赖标准库。"""
import re


def flatten(text):
    """把任意空白（含换行）合并成一个空格并去掉首尾；None 当空串。"""
    return re.sub(r'\s+', ' ', text or '').strip()


def clip(text, limit):
    """超过 ``limit`` 个字就截到 ``limit``、去掉尾部空白再加「…」；不超过原样返回。"""
    text = text or ''
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + '…'

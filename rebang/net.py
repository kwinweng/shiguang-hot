"""公开网页和图片的一次下载：不带登录态、不带 Cookie，25 秒超时，跟随跳转。

带登录态或密钥的请求不走这里，各自守着发送边界：微博接口（``bloggers.weibo``）、
微信读书会话（``bloggers.weread``）、翻译接口（``translate``）。热搜（``hotsearch.http``）
要把失败分成短错误码写进信封，也单独实现。订阅源（``ingest.core``、``bloggers.run``）暂时借用旧站的
``shiguang.ingest.http``（带条件请求和拦截页识别），第 3 步归档旧站时搬过来。见 docs/ARCHITECTURE.md。
"""
import subprocess

TIMEOUT_SECONDS = 25


def curl_get(url, *, referer=None, text=False):
    """返回响应体（``text=True`` 时为 str）。curl 失败、HTTP 错误或内容为空都抛 RuntimeError。"""
    args = ['curl', '-sL', '--fail', '-m', str(TIMEOUT_SECONDS), '-A', 'Mozilla/5.0']
    if referer:
        args += ['-e', referer]
    result = subprocess.run(args + [url], capture_output=True, text=text)
    body = result.stdout
    if result.returncode or not (body.strip() if text else body):
        raise RuntimeError(f'curl {result.returncode}')
    return body

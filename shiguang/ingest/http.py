"""One public HTTP attempt, with bounded curl time and safe, structured errors."""
import ipaddress
import re
import socket
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit


class FetchFailure(Exception):
    def __init__(self, code, retry_at=None):
        super().__init__(code)  # Never include response bodies, URLs or curl stderr in diagnostics.
        self.code = code
        self.retry_at = retry_at


class BudgetExhausted(Exception):
    """Raised when a per-run monotonic deadline is exhausted (G3/N2)."""

    code = 'budget_exhausted'


@dataclass
class Response:
    status: int
    headers: dict
    body: bytes


UA = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)

DEFAULT_MAX_PAGE_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_REGISTRY_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_REDIRS = 5
DEFAULT_TIMEOUT_SECONDS = 25
_CURL_OPERATION_TIMEOUT = 28
_CURL_FILESIZE_EXCEEDED = 63
_REDIRECT_STATUSES = frozenset((301, 302, 303, 307, 308))
_DNS_LABEL = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$')
_FORBIDDEN_HOST_SUFFIXES = (
    '.localhost', '.local', '.internal', '.home.arpa', '.arpa', '.onion', '.localdomain',
)


def canonical_host(host):
    """Normalize a hostname for allowlist matching (aligned with rebang.contract.schema)."""
    return str(host or '').strip().lower().removesuffix('.').removeprefix('www.')


def is_public_ip(value):
    """Return True only for globally routable public IPv4/IPv6 addresses."""
    try:
        ip = ipaddress.ip_address(str(value).strip())
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def _is_ip_literal(host):
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    try:
        socket.inet_aton(host)
        return True
    except OSError:
        return False


def host_in_allowed_hosts(host, allowed_hosts):
    if not allowed_hosts:
        return False
    target = canonical_host(host)
    if not target:
        return False
    allowed = {canonical_host(h) for h in allowed_hosts if isinstance(h, str) and h.strip()}
    return target in allowed


def validate_public_https_url(url, *, allowed_hosts=None):
    """Validate that url is a public HTTPS URL with a DNS hostname (no IP literals/private hosts).

    When allowed_hosts is provided, the hostname must match an allowlisted domain.
    Raises FetchFailure('unsafe_url' | 'host_not_allowed') without leaking the URL.
    """
    if not isinstance(url, str) or not url:
        raise FetchFailure('unsafe_url')
    if any(c == '\\' or c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        raise FetchFailure('unsafe_url')
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise FetchFailure('unsafe_url') from None
    if parts.scheme != 'https' or not parts.netloc or not parts.hostname:
        raise FetchFailure('unsafe_url')
    if parts.username is not None or parts.password is not None:
        raise FetchFailure('unsafe_url')
    if port == 0:
        raise FetchFailure('unsafe_url')
    host = parts.hostname.lower().removesuffix('.')
    if not host or host.endswith('.') or '..' in host or len(host) > 253:
        raise FetchFailure('unsafe_url')
    if _is_ip_literal(host):
        raise FetchFailure('unsafe_url')
    if host == 'localhost' or any(host.endswith(suffix) for suffix in _FORBIDDEN_HOST_SUFFIXES):
        raise FetchFailure('unsafe_url')
    labels = host.split('.')
    if len(labels) < 2 or labels[-1].isdigit() or not all(_DNS_LABEL.fullmatch(label) for label in labels):
        raise FetchFailure('unsafe_url')
    if allowed_hosts is not None and not host_in_allowed_hosts(host, allowed_hosts):
        raise FetchFailure('host_not_allowed')
    return url


def verify_host_public_ips(host):
    """Resolve host via system DNS and ensure every returned IP is globally routable."""
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise FetchFailure('network') from None
    addrs = {info[4][0] for info in infos if info and info[4]}
    if not addrs or not all(is_public_ip(addr) for addr in addrs):
        raise FetchFailure('unsafe_url')


def _parse_response(header_bytes, body):
    blocks = re.split(rb'\r?\n\r?\n', header_bytes)
    parsed = None
    for block in blocks:
        lines = block.splitlines()
        if not lines or not re.match(rb'HTTP/\S+ \d{3}', lines[0]):
            continue
        status = int(lines[0].split()[1])
        fields = {}
        for line in lines[1:]:
            if b':' in line:
                name, value = line.split(b':', 1)
                fields[name.decode('latin1').lower()] = value.decode('latin1').strip()
        parsed = Response(status, fields, body)
    if parsed is None:
        raise FetchFailure('invalid_http')
    return parsed


def request(url, headers=None):
    with tempfile.TemporaryFile() as header_file:
        args = ['curl', '-q', '-sS', '-L', '--compressed', '--max-redirs', '5', '--max-time', '25',
                '--proto', '=http,https', '--proto-redir', '=http,https',
                '-A', UA, '-D', '/dev/fd/' + str(header_file.fileno())]
        for name, value in (headers or {}).items():
            if '\r' in value or '\n' in value:
                raise FetchFailure('invalid_validator')
            args.extend(['-H', name + ': ' + value])
        try:
            result = subprocess.run(args + [url], capture_output=True, pass_fds=(header_file.fileno(),))
        except OSError:
            raise FetchFailure('network') from None
        if result.returncode:
            raise FetchFailure('network')
        header_file.seek(0)
        header_bytes = header_file.read()
    return _parse_response(header_bytes, result.stdout)


def _format_curl_timeout(seconds):
    value = max(0.05, float(seconds))
    if value >= 1.0 and value.is_integer():
        return str(int(value))
    return f'{value:.3f}'.rstrip('0').rstrip('.')


def request_restricted(url, headers=None, *, allowed_hosts=None, max_bytes=DEFAULT_MAX_PAGE_BYTES,
                       max_redirs=DEFAULT_MAX_REDIRS, timeout=DEFAULT_TIMEOUT_SECONDS, check_dns=False,
                       deadline=None, monotonic=time.monotonic):
    """Restricted HTTPS-only fetch for discovery/registry adapters.

    Enforces HTTPS-only, no IP literals/private addresses, optional host allowlist across every
    redirect hop, bounded redirect count (<= 5), strict response byte cap, and optional per-hop
    monotonic deadline clamping (N2).
    """
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError('max_bytes must be a positive int')
    if isinstance(max_redirs, bool) or not isinstance(max_redirs, int) or not (0 <= max_redirs <= 5):
        raise ValueError('max_redirs must be in 0..5')
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError('timeout must be positive')
    if deadline is not None and (isinstance(deadline, bool) or not isinstance(deadline, (int, float))):
        raise ValueError('deadline must be numeric or None')
    current_url = url
    for hop in range(max_redirs + 1):
        if deadline is not None:
            remaining = float(deadline) - monotonic()
            if remaining <= 0.0:
                raise BudgetExhausted()
            hop_timeout = min(float(timeout), remaining)
        else:
            hop_timeout = float(timeout)
        timeout_arg = _format_curl_timeout(hop_timeout)
        validate_public_https_url(current_url, allowed_hosts=allowed_hosts)
        if check_dns:
            verify_host_public_ips(urlsplit(current_url).hostname)
        with tempfile.TemporaryFile() as header_file:
            args = [
                'curl', '-q', '-sS', '--compressed',
                '--max-redirs', str(max_redirs),
                '--max-time', timeout_arg,
                '--max-filesize', str(max_bytes),
                '--proto', '=https', '--proto-redir', '=https',
                '-A', UA, '-D', '/dev/fd/' + str(header_file.fileno()),
            ]
            for name, value in (headers or {}).items():
                if '\r' in value or '\n' in value:
                    raise FetchFailure('invalid_validator')
                args.extend(['-H', name + ': ' + value])
            try:
                result = subprocess.run(args + [current_url], capture_output=True, pass_fds=(header_file.fileno(),))
            except OSError:
                raise FetchFailure('network') from None
            if result.returncode == _CURL_FILESIZE_EXCEEDED:
                raise FetchFailure('response_too_large')
            if result.returncode == _CURL_OPERATION_TIMEOUT and deadline is not None and monotonic() >= float(deadline):
                raise BudgetExhausted()
            if result.returncode:
                raise FetchFailure('network')
            header_file.seek(0)
            header_bytes = header_file.read()
        if len(result.stdout) > max_bytes:
            raise FetchFailure('response_too_large')
        parsed = _parse_response(header_bytes, result.stdout)
        if parsed.status in _REDIRECT_STATUSES and parsed.headers.get('location'):
            if hop >= max_redirs:
                raise FetchFailure('too_many_redirects')
            current_url = urljoin(current_url, parsed.headers['location'].strip())
            continue
        return parsed
    raise FetchFailure('too_many_redirects')


def check(response, now):
    if response.status in (401, 403):
        raise FetchFailure('blocked')
    if response.status == 429:
        value = response.headers.get('retry-after', '')
        try:
            retry = now + timedelta(seconds=int(value)) if value.isdigit() else parsedate_to_datetime(value)
            if retry.tzinfo is None:
                retry = retry.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError, OverflowError):
            retry = now + timedelta(hours=1)
        raise FetchFailure('rate_limited', retry)
    if response.status >= 500:
        raise FetchFailure('http_5xx')
    if response.status not in (200, 304):
        raise FetchFailure('http_status')
    # Inspect HTML challenge/login markers, not ordinary words inside news/feed content.
    if (response.status == 200 and
            re.search(rb'<(?:html|!doctype html)\b', response.body[:1024], re.I)):
        if re.search(rb'<title[^>]*>[^<]*(?:captcha|sign in|log in|access denied)|cf-chl-|g-recaptcha',
                     response.body, re.I):
            raise FetchFailure('blocked')
        if re.search(rb'id=["\x27]login_form|type=["\x27]password', response.body, re.I):
            # Full public article pages often embed an optional header/footer account modal.
            # Keep blocking small login walls or pages lacking an <article> body.
            has_article = len(response.body) >= 32768 and bool(re.search(rb'<article\b', response.body, re.I))
            if not has_article:
                raise FetchFailure('blocked')

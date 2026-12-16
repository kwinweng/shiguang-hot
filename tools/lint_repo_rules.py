#!/usr/bin/env python3
"""Executable repository rule linter.

Replaces unstructured prose rules previously scattered across AGENTS.md,
DESIGN-SYSTEM.md, CONTRACT.md, MODULES.md, OPERATIONS.md, DECISIONS.md, and
NOT-DOING.md with deterministic static and schema checks.
"""
from __future__ import annotations

import argparse
import ast
import importlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import get_args

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FORBIDDEN_TRACKED_NAMES = {
    '.env',
    'weibo-cookie.txt',
    'weread-session.json',
}
FORBIDDEN_TRACKED_SUFFIXES = ('.pem', '.key')
FORBIDDEN_TRACKED_PREFIXES = ('.env.', 'id_rsa')

SECRET_CONTENT_PATTERNS = (
    ('hardcoded-openai-or-deepseek-key', re.compile(r'''['"]sk-[A-Za-z0-9]{20,}['"]''')),
    ('hardcoded-weibo-cookie', re.compile(r'Cookie:\s*SUB=[A-Za-z0-9_%-]{10,}')),
    ('hardcoded-translate-api-key', re.compile(r'''REBANG_TRANSLATE_API_KEY\s*=\s*['"][A-Za-z0-9._-]{12,}['"]''')),
)

LOOKBEHIND_RE = re.compile(r'\(\?<[=!]')
MARKDOWN_LINK_RE = re.compile(r'\[[^\]]+\]\(([^)#]+?)(?:#[^)]+)?\)')


def _tracked_files(root: Path) -> list[str]:
    if not (root / '.git').exists():
        return [
            p.relative_to(root).as_posix()
            for p in sorted(root.rglob('*'))
            if p.is_file() and '.git' not in p.parts
        ]
    out = subprocess.check_output(['git', '-C', str(root), 'ls-files', '-z'])
    return [entry.decode('utf-8') for entry in out.split(b'\0') if entry]


def check_claude_md_pointer(root: Path) -> list[str]:
    path = root / 'CLAUDE.md'
    if not path.is_file():
        return ['CLAUDE.md: missing (must contain single line "@AGENTS.md")']
    if path.read_text(encoding='utf-8') != '@AGENTS.md\n':
        return ['CLAUDE.md: must contain exactly "@AGENTS.md\\n"']
    return []


def check_no_secrets_or_private_files(root: Path) -> list[str]:
    errors: list[str] = []
    for rel in _tracked_files(root):
        name = Path(rel).name
        if (name in FORBIDDEN_TRACKED_NAMES
                or name.endswith(FORBIDDEN_TRACKED_SUFFIXES)
                or name.startswith(FORBIDDEN_TRACKED_PREFIXES)):
            errors.append(f'secrets: forbidden tracked credential/env file {rel}')
            continue
        if rel.startswith('tests/fixtures/') or rel.startswith('tests/'):
            continue
        path = root / rel
        if not path.is_file() or path.suffix.lower() not in ('.py', '.js', '.sh', '.json', '.yml', '.yaml', '.md', '.html', '.css'):
            continue
        text = path.read_text(encoding='utf-8', errors='ignore')
        for label, pattern in SECRET_CONTENT_PATTERNS:
            if pattern.search(text):
                errors.append(f'secrets: {label} detected in {rel}')
    return errors


def check_translate_flash_only(root: Path) -> list[str]:
    path = root / 'tools/translate_deepseek.py'
    if not path.is_file():
        return ['translate: missing tools/translate_deepseek.py']
    source = path.read_text(encoding='utf-8')
    tree = ast.parse(source, filename=str(path))
    model_values = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == 'MODEL':
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        model_values.append(node.value.value)
    errors: list[str] = []
    if model_values != ['deepseek-flash']:
        errors.append(f'translate: MODEL in tools/translate_deepseek.py must be exact "deepseek-flash", got {model_values!r}')
    if re.search(r'deepseek-pro', source, re.IGNORECASE):
        errors.append('translate: forbidden model reference "deepseek-pro" found in tools/translate_deepseek.py')
    return errors


def check_js_no_lookbehind(root: Path) -> list[str]:
    errors: list[str] = []
    web_dir = root / 'web-v11'
    if not web_dir.is_dir():
        return ['frontend: missing web-v11/']
    for js_file in sorted(web_dir.rglob('*.js')):
        text = js_file.read_text(encoding='utf-8')
        match = LOOKBEHIND_RE.search(text)
        if match:
            line = text.count('\n', 0, match.start()) + 1
            rel = js_file.relative_to(root).as_posix()
            errors.append(f'frontend: regex lookbehind forbidden for Safari < 16.4 compatibility in {rel}:{line}')
    return errors


def check_motion_tokens_synced(root: Path) -> list[str]:
    css_path = root / 'web-v11/app.css'
    js_path = root / 'web-v11/app.js'
    if not css_path.is_file() or not js_path.is_file():
        return ['motion: missing web-v11/app.css or web-v11/app.js']
    css = css_path.read_text(encoding='utf-8')
    js = js_path.read_text(encoding='utf-8')
    errors: list[str] = []

    css_tokens: dict[str, str] = {}
    for token in ('duration-fast', 'duration-base', 'duration-slow', 'ease-out'):
        m = re.search(rf'--{token}\s*:\s*([^;}}]+)', css)
        if not m:
            errors.append(f'motion: --{token} missing in web-v11/app.css')
        else:
            css_tokens[token] = m.group(1).strip()

    motion_block = re.search(r'const\s+MOTION\s*=\s*\{(?P<body>.*?)\};', js, re.DOTALL)
    if not motion_block:
        return errors + ['motion: MOTION object missing in web-v11/app.js']
    body = motion_block.group('body')

    for key, css_key in (('fast', 'duration-fast'), ('base', 'duration-base'), ('slow', 'duration-slow')):
        m = re.search(rf'get\s+{key}\(\)\s*\{{[^}}]*:\s*(\d+)\s*;', body)
        if not m:
            errors.append(f'motion: MOTION.{key} getter missing in web-v11/app.js')
            continue
        js_val = f'{m.group(1)}ms'
        if css_key in css_tokens and js_val != css_tokens[css_key]:
            errors.append(f'motion: MOTION.{key} ({js_val}) != app.css --{css_key} ({css_tokens[css_key]})')

    ease_m = re.search(r"""ease\s*:\s*['"]([^'"]+)['"]""", body)
    if not ease_m:
        errors.append('motion: MOTION.ease missing in web-v11/app.js')
    elif 'ease-out' in css_tokens and ease_m.group(1).strip() != css_tokens['ease-out']:
        errors.append(f'motion: MOTION.ease ({ease_m.group(1).strip()}) != app.css --ease-out ({css_tokens["ease-out"]})')
    return errors


def check_css_view_and_motion_invariants(root: Path) -> list[str]:
    css_path = root / 'web-v11/app.css'
    if not css_path.is_file():
        return ['css: missing web-v11/app.css']
    css = css_path.read_text(encoding='utf-8')
    errors: list[str] = []

    view_match = re.search(r'(?m)^\.view\s*\{([^}]+)\}', css)
    if not view_match:
        errors.append('css: .view rule missing in web-v11/app.css')
    else:
        body = view_match.group(1)
        if re.search(r'display\s*:\s*none', body):
            errors.append('css: .view must not use display:none (use visibility:hidden + content-visibility:hidden)')
        if 'visibility:hidden' not in body.replace(' ', '') or 'content-visibility:hidden' not in body.replace(' ', ''):
            errors.append('css: .view must set visibility:hidden and content-visibility:hidden')

    reduced = re.search(r'@media\s*\(prefers-reduced-motion\s*:\s*reduce\)\s*\{(?P<body>.*?\}\s*\})', css, re.DOTALL)
    if not reduced:
        errors.append('css: missing @media (prefers-reduced-motion:reduce) rule in web-v11/app.css')
    else:
        rbody = reduced.group('body').replace(' ', '')
        for token in ('--duration-fast:0ms', '--duration-base:0ms', '--duration-slow:0ms'):
            if token not in rbody:
                errors.append(f'css: prefers-reduced-motion must zero {token}')

    hot_tabs_blocks = re.findall(r'\.hot-tabs\s*\{([^}]+)\}', css)
    if not hot_tabs_blocks:
        errors.append('css: .hot-tabs rule missing in web-v11/app.css')
    elif not any(re.search(r'display\s*:\s*(?:grid|flex)\b', b) for b in hot_tabs_blocks):
        errors.append('css: .hot-tabs must keep horizontal display:grid or display:flex layout')
    return errors


def check_index_html_invariants(root: Path) -> list[str]:
    html_path = root / 'web-v11/index.html'
    if not html_path.is_file():
        return ['html: missing web-v11/index.html']
    html = html_path.read_text(encoding='utf-8')
    errors: list[str] = []
    if not re.search(r'<meta\s+name="robots"\s+content="noindex,\s*nofollow"', html, re.IGNORECASE):
        errors.append('html: web-v11/index.html must include <meta name="robots" content="noindex,nofollow">')
    if not re.search(r'<meta\s+name="referrer"\s+content="same-origin"', html, re.IGNORECASE):
        errors.append('html: web-v11/index.html must include <meta name="referrer" content="same-origin">')
    viewport = re.search(r'<meta\s+name="viewport"\s+content="([^"]+)"', html, re.IGNORECASE)
    if not viewport:
        errors.append('html: web-v11/index.html missing viewport meta tag')
    else:
        vp = viewport.group(1).lower()
        if 'user-scalable=no' in vp or 'maximum-scale=1' in vp:
            errors.append('html: viewport must not disable pinch zoom (user-scalable=no / maximum-scale=1)')
    for match in re.finditer(r'<(?:script|link)\b[^>]*(?:src|href)=["\'](https?:)?//', html, re.IGNORECASE):
        errors.append(f'html: external CDN dependency forbidden in zero-dep web-v11/index.html: {match.group(0)}')
    return errors


def check_icon_invariants(root: Path) -> list[str]:
    """v2 图标不变量（item:677 e9755）：功能图标统一使用内联 Lucide 24×24、stroke-width="1.6"、round 端点线性 SVG，严禁外部图标/字库 CDN。"""
    errors: list[str] = []
    web = root / 'web-v11'
    external_cdn_re = re.compile(
        r'(?:fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com|zeoseven\.com|lucide\.dev)',
        re.IGNORECASE,
    )
    for path in sorted(web.rglob('*')):
        if path.is_file() and path.suffix in ('.html', '.js', '.css', '.svg', '.json'):
            text = path.read_text(encoding='utf-8', errors='ignore')
            m = external_cdn_re.search(text)
            if m:
                errors.append(f'icons: external icon/font CDN forbidden in {path.relative_to(root).as_posix()}: {m.group(0)}')
    html_path = web / 'index.html'
    if html_path.is_file():
        html = html_path.read_text(encoding='utf-8')
        for idx, tag in enumerate(re.findall(r'<svg\b[^>]*class="[^"]*\bico\b[^"]*"[^>]*>', html)):
            required = (
                'viewBox="0 0 24 24"',
                'fill="none"',
                'stroke="currentColor"',
                'stroke-width="1.6"',
                'stroke-linecap="round"',
                'stroke-linejoin="round"',
            )
            if any(attr not in tag for attr in required):
                errors.append(
                    f'icons: index.html svg.ico[{idx}] must have viewBox="0 0 24 24" fill="none" '
                    f'stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"'
                )
    lib_path = web / 'lib.js'
    if lib_path.is_file():
        lib = lib_path.read_text(encoding='utf-8')
        expected = 'viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"'
        if expected not in lib:
            errors.append(f'icons: web-v11/lib.js icon() helper must emit {expected}')
    return errors


def check_contract_and_types_sync(root: Path) -> list[str]:
    errors: list[str] = []
    if root.resolve() == ROOT.resolve():
        from rebang.contract import schema, types as ctypes
        literal_pairs = (
            ('ItemKind', ctypes.ItemKind, schema.KINDS),
            ('NewsBodyStatus', ctypes.NewsBodyStatus, schema.NEWS_BODY_STATUSES),
            ('ProviderStatus', ctypes.ProviderStatus, schema.PROVIDER_STATUS),
            ('MediaType', ctypes.MediaType, schema.MEDIA_TYPES),
            ('MetricKey', ctypes.MetricKey, schema.METRIC_KEYS),
            ('QuoteKind', ctypes.QuoteKind, schema.QUOTE_KINDS),
            ('BlockType', ctypes.BlockType, schema.BLOCK_TYPES),
        )
        for name, lit, expected in literal_pairs:
            actual = get_args(lit)
            if actual != expected:
                errors.append(f'contract-types: {name} {actual!r} != schema {expected!r}')

    channels_path = root / 'rebang/contract/channels.json'
    if channels_path.is_file():
        channels = json.loads(channels_path.read_text(encoding='utf-8'))
        slugs = [c['slug'] for c in channels.get('channels', [])]
        if 'world' in slugs:
            errors.append('contract: legacy "world" channel must remain merged into "current"')
        source_ids = [s['id'] for c in channels.get('channels', []) for s in c.get('sources', [])]
        if 'reorx_share' in source_ids:
            errors.append('contract: excluded source "reorx_share" must not appear in channels.json')
        if len(source_ids) != len(set(source_ids)):
            errors.append('contract: duplicate source_id across channels.json')

    hotsearch_path = root / 'rebang/contract/hotsearch.json'
    if hotsearch_path.is_file():
        hot = json.loads(hotsearch_path.read_text(encoding='utf-8'))
        seen_orders: set[int] = set()
        for p in hot.get('providers', []):
            pid = p.get('id')
            if pid == 'weibo' and p.get('enabled', False):
                errors.append('contract: hotsearch must not enable "weibo" (NOT-DOING)')
            if p.get('enabled', False):
                for req_key in ('id', 'name', 'order', 'endpoint', 'stability'):
                    if req_key not in p or p[req_key] in (None, ''):
                        errors.append(f'contract: enabled hotsearch provider {pid!r} missing required field {req_key!r}')
                order = p.get('order')
                if isinstance(order, int):
                    if order in seen_orders:
                        errors.append(f'contract: duplicate hotsearch provider order {order}')
                    seen_orders.add(order)
                adapter = root / f'rebang/hotsearch/providers/{pid}.py'
                if not adapter.is_file():
                    errors.append(f'contract: enabled hotsearch provider {pid!r} missing adapter {adapter.relative_to(root)}')
                elif root.resolve() == ROOT.resolve():
                    mod = importlib.import_module(f'rebang.hotsearch.providers.{pid}')
                    if not callable(getattr(mod, 'fetch', None)):
                        errors.append(f'contract: hotsearch provider {pid!r} must export callable fetch()')

    push_select = root / 'rebang/push/select.py'
    if push_select.is_file():
        tree = ast.parse(push_select.read_text(encoding='utf-8'), filename=str(push_select))
        max_items = [
            node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == 'MAX_ITEMS' for t in node.targets)
            and isinstance(node.value, ast.Constant)
        ]
        if not max_items or not isinstance(max_items[0], int) or max_items[0] > 5:
            errors.append(f'push: MAX_ITEMS in rebang/push/select.py must be <= 5, got {max_items!r}')
    push_dir = root / 'rebang/push'
    if push_dir.is_dir():
        for py in sorted(push_dir.glob('*.py')):
            text = py.read_text(encoding='utf-8')
            if re.search(r'\b(urllib\.request\.urlopen|requests\.post|httpx\.post|smtplib)\b', text):
                errors.append(f'push: live external send forbidden in {py.relative_to(root)} (08:30 push is dry-run only)')
    return errors


def check_publisher_entry_guards(root: Path) -> list[str]:
    errors: list[str] = []
    checks = (
        ('tools/rebang_refresh.sh', 'refresh refused:', '--no-publish'),
        ('tools/publish_pages.sh', 'direct Pages push refused:', '--dry-run'),
        ('tools/box_scrape.py', '--no-publish', '--test-dir'),
    )
    for rel, needle_a, needle_b in checks:
        path = root / rel
        if not path.is_file():
            errors.append(f'publisher: missing {rel}')
            continue
        text = path.read_text(encoding='utf-8')
        if needle_a not in text or needle_b not in text:
            errors.append(f'publisher: {rel} missing required safety guard ({needle_a!r} / {needle_b!r})')
    return errors


def check_doc_hygiene(root: Path, max_agents_bytes: int | None = None) -> list[str]:
    errors: list[str] = []
    agents_path = root / 'AGENTS.md'
    if not agents_path.is_file():
        return ['docs: missing AGENTS.md']
    raw = agents_path.read_bytes()
    if max_agents_bytes is not None and len(raw) > max_agents_bytes:
        errors.append(f'docs: AGENTS.md is {len(raw)} bytes, exceeding budget of {max_agents_bytes} bytes')

    md_files = [root / rel for rel in _tracked_files(root) if rel.endswith('.md') and (root / rel).is_file()]
    for md in md_files:
        text = md.read_text(encoding='utf-8')
        rel_md = md.relative_to(root).as_posix()
        for target in MARKDOWN_LINK_RE.findall(text):
            if '://' in target or target.startswith(('mailto:', '/')):
                continue
            resolved = (md.parent / target).resolve()
            if not resolved.exists():
                errors.append(f'docs: broken relative link in {rel_md}: {target}')
        if rel_md in ('AGENTS.md', 'README.md'):
            if '/workspace/' in text:
                errors.append(f'docs: stale /workspace/ box path in {rel_md}')
            if '6 频道' in text:
                errors.append(f'docs: stale "6 频道" reference in {rel_md} (repo has 5 channels)')
    return errors


DEFAULT_MAX_AGENTS_BYTES = 1024


def lint_repo(root: Path = ROOT, *, check_docs: bool = True, max_agents_bytes: int | None = DEFAULT_MAX_AGENTS_BYTES) -> list[str]:
    errors: list[str] = []
    errors.extend(check_claude_md_pointer(root))
    errors.extend(check_no_secrets_or_private_files(root))
    errors.extend(check_translate_flash_only(root))
    errors.extend(check_js_no_lookbehind(root))
    errors.extend(check_motion_tokens_synced(root))
    errors.extend(check_css_view_and_motion_invariants(root))
    errors.extend(check_index_html_invariants(root))
    errors.extend(check_icon_invariants(root))
    errors.extend(check_contract_and_types_sync(root))
    errors.extend(check_publisher_entry_guards(root))
    if check_docs:
        errors.extend(check_doc_hygiene(root, max_agents_bytes=max_agents_bytes))
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Lint executable repository rules.')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--no-check-docs', action='store_true', help='Skip markdown link and AGENTS.md budget checks.')
    parser.add_argument('--max-agents-bytes', type=int, default=DEFAULT_MAX_AGENTS_BYTES)
    args = parser.parse_args(argv)
    errors = lint_repo(args.root, check_docs=not args.no_check_docs, max_agents_bytes=args.max_agents_bytes)
    if errors:
        for err in errors:
            print(f'FAIL: {err}', file=sys.stderr)
        return 1
    print('repo rules ok')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

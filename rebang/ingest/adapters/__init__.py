"""Extensible ingest adapters and shared contracts (item:841-A)."""
from __future__ import annotations

from rebang.bloggers.common import blocks_text
from rebang.contract.schema import SELF_BODIED_ADAPTERS

from .cookbook_registry import (
    collect_cookbook_registry,
    parse_registry_yaml,
    render_cookbook_url,
    select_cookbook_entries,
)
from .first_seen import (
    BudgetExhausted,
    DEFAULT_FIRST_SEEN_PATH,
    FirstSeenStore,
    apply_discovery_baseline,
    extract_article_published_at,
    extract_article_title,
    normalize_url,
    parse_timestamp,
)
from .html_list_sitemap import (
    collect_html_list,
    collect_sitemap,
    parse_html_list,
    parse_sitemap,
    parse_sitemap_xml,
)
from .qwen_api import (
    QWEN_API_MAX_BYTES,
    build_qwen_article_url,
    collect_qwen_api,
    parse_qwen_articles,
    validate_qwen_api_url,
)

SKIP_EXTRACTION_KEY = '_skip_extraction'


def apply_self_bodied_blocks(item: dict, blocks: list[dict]) -> dict:
    """Contract B4: an adapter that directly supplies blocks must bind body, mark article, and skip extraction."""
    if not isinstance(blocks, list) or not blocks:
        raise ValueError('self-bodied adapter must supply non-empty blocks list')
    body = blocks_text(blocks)
    item['blocks'] = blocks
    item['body'] = body
    item['web_body_source'] = 'article'
    item[SKIP_EXTRACTION_KEY] = True
    return item


def is_self_bodied_item(item: dict) -> bool:
    """Return True when an item already carries adapter-provided article blocks and must skip extraction."""
    return bool(item.get(SKIP_EXTRACTION_KEY)) or (
        item.get('web_body_source') == 'article' and bool(item.get('blocks'))
    )


__all__ = [
    'BudgetExhausted',
    'DEFAULT_FIRST_SEEN_PATH',
    'FirstSeenStore',
    'QWEN_API_MAX_BYTES',
    'SELF_BODIED_ADAPTERS',
    'SKIP_EXTRACTION_KEY',
    'apply_discovery_baseline',
    'apply_self_bodied_blocks',
    'build_qwen_article_url',
    'collect_cookbook_registry',
    'collect_html_list',
    'collect_qwen_api',
    'collect_sitemap',
    'extract_article_published_at',
    'extract_article_title',
    'is_self_bodied_item',
    'normalize_url',
    'parse_html_list',
    'parse_qwen_articles',
    'parse_registry_yaml',
    'parse_sitemap',
    'parse_sitemap_xml',
    'parse_timestamp',
    'render_cookbook_url',
    'select_cookbook_entries',
    'validate_qwen_api_url',
]

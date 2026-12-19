"""数据契约：配置加载 + 纯标准库校验 + TypedDict 类型定义。"""
from .schema import (ITEMS_SCHEMA, HOTSEARCH_SCHEMA, HEALTH_SCHEMA, ContractError, SOURCE_ADAPTERS, SOURCE_GROUPS,
                     SOURCE_TYPES, canonical_channel, channel_slugs, load_bloggers, load_channels, load_hotsearch,
                     require_full_source_ids, sanitize_http_url, source_adapter, source_channel,
                     summary_only_source_ids, telegram_accounts, validate_hotsearch, validate_item,
                     validate_items_envelope, zh_hint_source_ids)
from .types import (BlockType, BloggerComment, BloggerMedia, BloggerPayload, BloggerQuote, ContentBlock, ContractItem,
                    HotsearchEntry, HotsearchPayload, HotsearchProviderPayload, ImageRef, ItemKind, ItemsEnvelope,
                    LocalImageRef, MediaType, MetricKey, NewsBodyStatus, NewsQuote, ProviderStatus, QuoteKind,
                    StatusRow, TgComment, TgMedia, TgMeta, TgReaction, TranslationPayload)

__all__ = ['canonical_channel', 'ITEMS_SCHEMA', 'HOTSEARCH_SCHEMA', 'HEALTH_SCHEMA', 'ContractError',
           'SOURCE_ADAPTERS', 'SOURCE_GROUPS', 'SOURCE_TYPES', 'channel_slugs', 'load_bloggers', 'load_channels',
           'load_hotsearch', 'require_full_source_ids', 'sanitize_http_url', 'source_adapter', 'source_channel',
           'summary_only_source_ids',
           'telegram_accounts', 'validate_hotsearch', 'validate_item', 'validate_items_envelope', 'zh_hint_source_ids',
           'BlockType', 'BloggerComment', 'BloggerMedia', 'BloggerPayload', 'BloggerQuote', 'ContentBlock',
           'ContractItem', 'HotsearchEntry', 'HotsearchPayload', 'HotsearchProviderPayload', 'ImageRef', 'ItemKind',
           'ItemsEnvelope', 'LocalImageRef', 'MediaType', 'MetricKey', 'NewsBodyStatus', 'NewsQuote', 'ProviderStatus',
           'QuoteKind', 'StatusRow', 'TgComment', 'TgMedia', 'TgMeta', 'TgReaction', 'TranslationPayload']

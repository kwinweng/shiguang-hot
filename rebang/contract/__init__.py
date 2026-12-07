"""数据契约：配置加载 + 纯标准库校验 + TypedDict 类型定义。"""
from .schema import (ITEMS_SCHEMA, HOTSEARCH_SCHEMA, HEALTH_SCHEMA, ContractError, canonical_channel, channel_slugs, load_bloggers,
                     load_channels, load_hotsearch, source_channel, telegram_accounts, validate_hotsearch, validate_item,
                     validate_items_envelope)
from .types import (BlockType, BloggerComment, BloggerMedia, BloggerPayload, BloggerQuote, ContentBlock, ContractItem,
                    HotsearchEntry, HotsearchPayload, HotsearchProviderPayload, ImageRef, ItemKind, ItemsEnvelope,
                    LocalImageRef, MediaType, MetricKey, NewsBodyStatus, NewsQuote, ProviderStatus, QuoteKind,
                    StatusRow, TgComment, TgMedia, TgMeta, TgReaction, TranslationPayload)

__all__ = ['canonical_channel', 'ITEMS_SCHEMA', 'HOTSEARCH_SCHEMA', 'HEALTH_SCHEMA', 'ContractError', 'channel_slugs', 'load_bloggers', 'load_channels',
           'load_hotsearch', 'source_channel', 'telegram_accounts', 'validate_hotsearch', 'validate_item', 'validate_items_envelope',
           'BlockType', 'BloggerComment', 'BloggerMedia', 'BloggerPayload', 'BloggerQuote', 'ContentBlock',
           'ContractItem', 'HotsearchEntry', 'HotsearchPayload', 'HotsearchProviderPayload', 'ImageRef', 'ItemKind',
           'ItemsEnvelope', 'LocalImageRef', 'MediaType', 'MetricKey', 'NewsBodyStatus', 'NewsQuote', 'ProviderStatus',
           'QuoteKind', 'StatusRow', 'TgComment', 'TgMedia', 'TgMeta', 'TgReaction', 'TranslationPayload']

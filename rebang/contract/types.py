"""Typed contract definitions for rebang items, hotsearch, and health payloads.

These TypedDict and Literal types mirror ``rebang/contract/schema.py`` and replace
prose schema tables. ``tools/lint_repo_rules.py`` checks the shared enum declarations against runtime constants in ``schema.py``.
"""
from typing import Literal, NotRequired, TypedDict

ItemKind = Literal['news', 'post']
NewsBodyStatus = Literal['unknown', 'full', 'summary', 'quote', 'media']
ProviderStatus = Literal['ok', 'empty', 'error']
MediaType = Literal['image', 'video', 'gif', 'youtube']
MetricKey = Literal['reply', 'repost', 'like', 'quote', 'bookmark', 'view']
QuoteKind = Literal['reply', 'forward']
BlockType = Literal['p', 'h', 'quote', 'ul', 'ol', 'img', 'pre', 'hr']


class ImageRef(TypedDict):
    url: str
    width: NotRequired[int]
    height: NotRequired[int]


class LocalImageRef(TypedDict):
    path: str
    rel: NotRequired[str]
    width: NotRequired[int]
    height: NotRequired[int]
    alt: NotRequired[str]


class FinanceCell(TypedDict):
    text: str
    header: bool


class FinanceTable(TypedDict):
    caption: str
    columns: list[str]
    rows: list[list[FinanceCell]]
    note: str


class ContentBlock(TypedDict):
    type: BlockType
    text: NotRequired[str]
    level: NotRequired[int]
    items: NotRequired[list[str]]
    src: NotRequired[str]
    width: NotRequired[int]
    height: NotRequired[int]
    alt: NotRequired[str]
    local: NotRequired[LocalImageRef]
    missing: NotRequired[bool]
    table: NotRequired[FinanceTable]


class TranslationPayload(TypedDict):
    title: str
    summary: str
    engine: str
    label: Literal['机器翻译']
    body: NotRequired[str]
    blocks: NotRequired[list[ContentBlock]]
    body_pending: NotRequired[bool]
    summary_source: NotRequired[str]


class BloggerMedia(TypedDict):
    type: MediaType
    url: str
    preview_url: NotRequired[str]
    duration_ms: NotRequired[int]


class BloggerQuote(TypedDict):
    handle: str
    text: str
    display_name: NotRequired[str]
    published_at: NotRequired[str]
    url: NotRequired[str]


class BloggerReplyTo(TypedDict):
    handle: str
    text: NotRequired[str]
    text_zh: NotRequired[str]
    url: NotRequired[str]


class BloggerComment(TypedDict):
    handle: str
    text: str
    display_name: NotRequired[str]
    avatar: NotRequired[str]
    published_at: NotRequired[str]
    url: NotRequired[str]
    like: NotRequired[int]
    text_zh: NotRequired[str]


class BloggerPayload(TypedDict):
    platform: str
    handle: str
    display_name: str
    avatar: NotRequired[str | None]
    verified: NotRequired[bool]
    metrics: NotRequired[dict[MetricKey, int]]
    media: NotRequired[list[BloggerMedia]]
    quote: NotRequired[BloggerQuote | None]
    reply_to: NotRequired[BloggerReplyTo]
    comments: NotRequired[list[BloggerComment]]


class NewsQuote(TypedDict):
    kind: QuoteKind
    source_name: str
    url: str
    text: str


class TgReaction(TypedDict):
    emoji: str
    count: int
    label: NotRequired[str]


class TgComment(TypedDict):
    display_name: str
    text: str
    id: NotRequired[str]
    published_at: NotRequired[str]
    reply_to: NotRequired[str]
    reply_to_id: NotRequired[str]
    reply_text: NotRequired[str]


class TgMedia(TypedDict):
    type: Literal['image', 'video']
    url: str
    preview_url: NotRequired[str]


class TgMeta(TypedDict):
    views: NotRequired[int]
    views_label: NotRequired[str]
    reactions: NotRequired[list[TgReaction]]
    comments_total: NotRequired[int]
    comments: NotRequired[list[TgComment]]
    media: NotRequired[list[TgMedia]]
    video_unavailable: NotRequired[bool]
    fetched_at: NotRequired[str]


class ContractItem(TypedDict):
    id: str
    kind: ItemKind
    source_id: str
    source_name: str
    title: str
    summary: str
    url: str
    published_at: str
    lang: str
    channel: NotRequired[str | None]
    body: NotRequired[str]
    body_status: NotRequired[NewsBodyStatus]
    fetched_at: NotRequired[str]
    image: NotRequired[ImageRef | None]
    image_local: NotRequired[LocalImageRef | None]
    translated: NotRequired[bool]
    translation: NotRequired[TranslationPayload | None]
    highlight: NotRequired[bool]
    highlight_date: NotRequired[str]
    published_at_verified: NotRequired[bool]
    fold_preferred: NotRequired[bool]
    feed_attribution: NotRequired[bool]
    blogger: NotRequired[BloggerPayload]
    quote: NotRequired[NewsQuote | None]
    tg: NotRequired[TgMeta | None]
    blocks: NotRequired[list[ContentBlock] | None]


class StatusRow(TypedDict):
    id: str
    status: str


class TranslationStats(TypedDict):
    available: bool
    translated: int
    untranslated: int


class ItemsEnvelope(TypedDict):
    schema: Literal['rebang.items/1']
    producer: str
    generated_at: str
    items: list[ContractItem]
    sources: NotRequired[list[StatusRow]]
    platforms: NotRequired[list[StatusRow]]
    translation: NotRequired[TranslationStats]


class HotsearchEntry(TypedDict):
    rank: int
    title: str
    url: str
    pinned: NotRequired[bool]
    hot_score: NotRequired[int | None]
    hot_label: NotRequired[str]
    summary: NotRequired[str]
    image: NotRequired[str | None]


class HotsearchProviderPayload(TypedDict):
    id: str
    name: str
    status: ProviderStatus
    fetched_at: str | None
    items: list[HotsearchEntry]
    error: NotRequired[str]


class HotsearchPayload(TypedDict):
    schema: Literal['rebang.hotsearch/1']
    generated_at: str
    providers: list[HotsearchProviderPayload]


HealthStatus = Literal['login_expired', 'failed', 'stale', 'empty', 'not_configured', 'unknown', 'disabled', 'ok']


class HealthSource(TypedDict):
    id: str
    name: str
    group: str
    status: HealthStatus
    last_ok_at: str | None
    count: int
    run_count: int | None
    reason: str | None
    issue_since: str | None


class HealthPlatform(HealthSource):
    accounts: list[HealthSource]


class HealthSnapshot(TypedDict):
    schema: Literal['rebang.source-health/1']
    generated_at: str
    sources: list[HealthSource | HealthPlatform]

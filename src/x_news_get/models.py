from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class TweetMetrics(BaseModel):
    likes: int = 0
    retweets: int = 0
    replies: int = 0
    quotes: int = 0
    bookmarks: int = 0
    views: int = 0


class Tweet(BaseModel):
    tweet_id: str
    author_handle: str | None = None
    author_name: str | None = None
    author_followers: int | None = None
    author_verified: bool | None = None
    created_at: datetime | None = None
    text: str
    language: str | None = None
    metrics: TweetMetrics = Field(default_factory=TweetMetrics)
    tweet_url: str | None = None
    external_links: list[str] = Field(default_factory=list)
    media_urls: list[str] = Field(default_factory=list)
    tweet_type: str | None = None
    is_promoted: bool = False
    conversation_id: str | None = None
    in_reply_to_tweet_id: str | None = None
    in_reply_to_handle: str | None = None
    is_reply: bool = False
    source_type: Literal["search", "timeline"]
    source_key: str
    raw: dict[str, Any] = Field(default_factory=dict, repr=False)


class RateLimitSnapshot(BaseModel):
    limit: int | None = None
    remaining: int | None = None
    reset: float | None = None
    quota_limit: int | None = None
    quota_remaining: int | None = None


class TweetPage(BaseModel):
    tweets: list[Tweet]
    next_cursor: str | None = None
    rate_limit: RateLimitSnapshot = Field(default_factory=RateLimitSnapshot)
    raw_payload: dict[str, Any] = Field(default_factory=dict, repr=False)


class FetchResult(BaseModel):
    source_type: Literal["search", "timeline"]
    source_key: str
    collected_at: datetime
    since: datetime
    pages_fetched: int
    candidates_received: int
    discarded_before_since: int
    unparseable_dates: int
    tweets: list[Tweet]
    rate_limit: RateLimitSnapshot = Field(default_factory=RateLimitSnapshot)
    warnings: list[str] = Field(default_factory=list)


NewsCategory = Literal[
    "new_model",
    "research",
    "product",
    "industry",
    "policy",
    "opinion",
    "other",
]


class TweetAIEnrichment(BaseModel):
    tweet_id: str
    summary_cn: str = Field(min_length=1, max_length=200)
    category: NewsCategory
    relevance_score: int = Field(ge=0, le=100)
    quality_score: int = Field(ge=0, le=100)
    is_ai_news: bool
    semantic_key: str = Field(min_length=1, max_length=160)
    reject_reason: str | None = Field(default=None, max_length=200)


class TweetAIEnrichmentBatch(BaseModel):
    items: list[TweetAIEnrichment]

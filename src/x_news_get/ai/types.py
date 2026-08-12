from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from x_news_get.models import Tweet, TweetAIEnrichment


@dataclass(slots=True)
class AIEnrichmentOutcome:
    items: list[TweetAIEnrichment] = field(default_factory=list)
    failed_tweet_ids: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    total_cost_usd: float = 0.0


class TweetProcessor(Protocol):
    model: str

    async def enrich(self, tweets: list[Tweet]) -> AIEnrichmentOutcome: ...

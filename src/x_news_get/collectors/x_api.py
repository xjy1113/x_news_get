from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Literal

from x_news_get.clients.twitter_api45 import TwitterAPI45Client
from x_news_get.models import FetchResult, RateLimitSnapshot, Tweet, TweetPage

PageFetcher = Callable[[str | None], Awaitable[TweetPage]]
SourceType = Literal["search", "timeline"]


class XAPICollector:
    """Collect and time-filter paginated X messages."""

    def __init__(self, client: TwitterAPI45Client) -> None:
        self._client = client

    async def collect_search(
        self,
        query: str,
        *,
        lookback_hours: int,
        max_pages: int,
        search_type: str = "Latest",
        now: datetime | None = None,
    ) -> FetchResult:
        async def fetch(cursor: str | None) -> TweetPage:
            return await self._client.search(query, search_type=search_type, cursor=cursor)

        return await self._collect(
            source_type="search",
            source_key=query,
            lookback_hours=lookback_hours,
            max_pages=max_pages,
            fetch_page=fetch,
            now=now,
        )

    async def collect_timeline(
        self,
        screen_name: str,
        *,
        lookback_hours: int,
        max_pages: int,
        rest_id: str | None = None,
        now: datetime | None = None,
    ) -> FetchResult:
        normalized_handle = screen_name.lstrip("@")

        async def fetch(cursor: str | None) -> TweetPage:
            return await self._client.timeline(
                normalized_handle,
                rest_id=rest_id,
                cursor=cursor,
            )

        return await self._collect(
            source_type="timeline",
            source_key=normalized_handle,
            lookback_hours=lookback_hours,
            max_pages=max_pages,
            fetch_page=fetch,
            now=now,
        )

    @staticmethod
    async def _collect(
        *,
        source_type: SourceType,
        source_key: str,
        lookback_hours: int,
        max_pages: int,
        fetch_page: PageFetcher,
        now: datetime | None,
    ) -> FetchResult:
        collected_at = now or datetime.now(UTC)
        if collected_at.tzinfo is None:
            collected_at = collected_at.replace(tzinfo=UTC)
        collected_at = collected_at.astimezone(UTC)
        since = collected_at - timedelta(hours=lookback_hours)

        tweets_by_id: dict[str, Tweet] = {}
        seen_cursors: set[str] = set()
        cursor: str | None = None
        pages_fetched = 0
        candidates_received = 0
        discarded_before_since = 0
        unparseable_dates = 0
        warnings: list[str] = []
        rate_limit = RateLimitSnapshot()

        for _ in range(max_pages):
            page = await fetch_page(cursor)
            pages_fetched += 1
            rate_limit = page.rate_limit
            candidates_received += len(page.tweets)

            for tweet in page.tweets:
                if tweet.created_at is None:
                    unparseable_dates += 1
                    tweets_by_id.setdefault(tweet.tweet_id, tweet)
                elif tweet.created_at >= since:
                    tweets_by_id.setdefault(tweet.tweet_id, tweet)
                else:
                    discarded_before_since += 1

            dated_tweets = [tweet.created_at for tweet in page.tweets if tweet.created_at]
            all_dates_known = bool(page.tweets) and len(dated_tweets) == len(page.tweets)
            if all_dates_known and max(dated_tweets) < since:
                break

            next_cursor = page.next_cursor
            if not next_cursor:
                break
            if next_cursor in seen_cursors:
                warnings.append("API returned a repeated cursor; pagination stopped")
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor

        if unparseable_dates:
            warnings.append(
                f"{unparseable_dates} message(s) had no parseable timestamp and were retained"
            )

        tweets = sorted(
            tweets_by_id.values(),
            key=lambda tweet: tweet.created_at.timestamp() if tweet.created_at else float("-inf"),
            reverse=True,
        )
        return FetchResult(
            source_type=source_type,
            source_key=source_key,
            collected_at=collected_at,
            since=since,
            pages_fetched=pages_fetched,
            candidates_received=candidates_received,
            discarded_before_since=discarded_before_since,
            unparseable_dates=unparseable_dates,
            tweets=tweets,
            rate_limit=rate_limit,
            warnings=warnings,
        )

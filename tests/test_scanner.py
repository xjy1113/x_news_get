from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from x_news_get.models import FetchResult, Tweet, TweetMetrics
from x_news_get.scanner import ScanCoordinator, engagement_score, extractive_summary
from x_news_get.scanner_config import ScanDefinition, load_scan_definition
from x_news_get.storage.database import Database


def make_tweet(
    tweet_id: str,
    *,
    likes: int,
    source_type: str,
    source_key: str,
) -> Tweet:
    return Tweet(
        tweet_id=tweet_id,
        author_handle="AIAccount",
        created_at=datetime(2026, 8, 12, 12, 0, tzinfo=UTC),
        text=f"AI news {tweet_id}",
        metrics=TweetMetrics(likes=likes),
        source_type=source_type,  # type: ignore[arg-type]
        source_key=source_key,
        raw={"tweet_id": tweet_id},
    )


def make_result(source_type: str, source_key: str, tweets: list[Tweet]) -> FetchResult:
    now = datetime(2026, 8, 12, 12, 0, tzinfo=UTC)
    return FetchResult(
        source_type=source_type,  # type: ignore[arg-type]
        source_key=source_key,
        collected_at=now,
        since=now - timedelta(hours=24),
        pages_fetched=1,
        candidates_received=len(tweets),
        discarded_before_since=0,
        unparseable_dates=0,
        tweets=tweets,
    )


class FakeCollector:
    async def collect_timeline(
        self,
        screen_name: str,
        *,
        lookback_hours: int,
        max_pages: int,
        rest_id: str | None = None,
        now: datetime | None = None,
    ) -> FetchResult:
        del lookback_hours, max_pages, rest_id, now
        return make_result(
            "timeline",
            screen_name,
            [make_tweet("account-1", likes=5, source_type="timeline", source_key=screen_name)],
        )

    async def collect_search(
        self,
        query: str,
        *,
        lookback_hours: int,
        max_pages: int,
        search_type: str = "Latest",
        now: datetime | None = None,
    ) -> FetchResult:
        del lookback_hours, max_pages, now
        assert search_type == "Top"
        return make_result(
            "search",
            query,
            [
                make_tweet("account-1", likes=5, source_type="search", source_key=query),
                make_tweet("hot-2", likes=10, source_type="search", source_key=query),
                make_tweet("hot-1", likes=100, source_type="search", source_key=query),
            ],
        )


@pytest.mark.asyncio
async def test_scan_persists_account_tweets_and_global_keyword_top_n(tmp_path: Path) -> None:
    database = Database(f"sqlite:///{tmp_path / 'scan.db'}")
    definition = ScanDefinition(
        accounts=["@OpenAI"],
        keywords=["AI"],
        keyword_top_n=2,
        account_pages=1,
        keyword_pages=1,
    )
    coordinator = ScanCoordinator(
        collector=FakeCollector(),
        database=database,
        definition=definition,
    )

    first = await coordinator.run_once()
    second = await coordinator.run_once()

    assert first.status == "complete"
    assert first.observation_count == 3
    assert first.account_observation_count == 1
    assert first.keyword_hot_count == 2
    observations = database.observations_for_scan(first.scan_id)
    assert {row.tweet_id for row in observations} == {"account-1", "hot-1", "hot-2"}
    hot_rows = sorted(
        (row for row in observations if row.keyword_hot_rank is not None),
        key=lambda row: row.keyword_hot_rank or 0,
    )
    assert [(row.tweet_id, row.keyword_hot_rank) for row in hot_rows] == [
        ("hot-1", 1),
        ("hot-2", 2),
    ]
    assert all(row.ai_status == "disabled" for row in observations)
    assert second.observation_count == 3
    assert len(database.observations_for_scan(second.scan_id)) == 3
    assert first.scan_id != second.scan_id

    first_sources = database.source_scans_for_scan(first.scan_id)
    assert len(first_sources) == 2
    assert {row.selected_count for row in first_sources} == {1, 2}


def test_config_keeps_requested_chinese_keyword() -> None:
    definition = load_scan_definition(Path("config/scanner.yaml"))
    assert definition.interval_minutes == 30
    assert definition.keyword_top_n == 30
    assert "大模型" in definition.keywords
    assert definition.accounts[-2:] == ["kaborhning", "swaborhkaran"]


def test_local_summary_and_engagement_score_are_deterministic() -> None:
    tweet = make_tweet("1", likes=100, source_type="search", source_key="AI")
    tweet.metrics.retweets = 10
    assert engagement_score(tweet) == 120.0
    assert extractive_summary(" A\n\n B ") == "A B"

from datetime import UTC, datetime
from pathlib import Path

from x_news_get.models import Tweet, TweetAIEnrichment, TweetMetrics
from x_news_get.processing import EventAggregator
from x_news_get.scanner_config import ScanDefinition
from x_news_get.storage.database import Database, ObservationInput


def definition() -> ScanDefinition:
    return ScanDefinition(
        accounts=["OpenAI"],
        keywords=["AI"],
        min_ai_relevance_score=60,
        min_ai_quality_score=55,
    )


def save_enriched(
    database: Database,
    scan_id: int,
    tweet_id: str,
    *,
    likes: int,
    relevance: int,
    quality: int,
    is_news: bool,
    semantic_key: str,
) -> None:
    tweet = Tweet(
        tweet_id=tweet_id,
        author_handle="AILab",
        created_at=datetime(2026, 8, 12, 12, 0, tzinfo=UTC),
        text=f"Model announcement {semantic_key}",
        metrics=TweetMetrics(likes=likes),
        source_type="search",
        source_key="AI",
        raw={"tweet_id": tweet_id},
    )
    database.save_observations(
        scan_id,
        [
            ObservationInput(
                tweet=tweet,
                source_types={"search"},
                source_keys={"AI"},
                keyword_hot_rank=1,
                engagement_score=float(likes),
                content_summary=tweet.text,
            )
        ],
        ai_enabled=True,
    )
    database.apply_ai_enrichments(
        scan_id,
        [
            TweetAIEnrichment(
                tweet_id=tweet_id,
                summary_cn=f"模型事件 {semantic_key}",
                category="new_model",
                relevance_score=relevance,
                quality_score=quality,
                is_ai_news=is_news,
                semantic_key=semantic_key,
                reject_reason=None if is_news else "not news",
            )
        ],
        model="test-model",
    )


def test_filter_cross_scan_deduplication_and_event_aggregation(tmp_path: Path) -> None:
    database = Database(f"sqlite:///{tmp_path / 'events.db'}")
    database.create_schema()

    first_scan = database.create_scan(lookback_hours=24, keyword_top_n=30, ai_enabled=True)
    save_enriched(
        database,
        first_scan,
        "tweet-a",
        likes=100,
        relevance=90,
        quality=80,
        is_news=True,
        semantic_key="openai-launch-gpt-6",
    )
    save_enriched(
        database,
        first_scan,
        "tweet-b",
        likes=200,
        relevance=98,
        quality=95,
        is_news=True,
        semantic_key="openai-launch-gpt-6",
    )
    save_enriched(
        database,
        first_scan,
        "low-quality",
        likes=1000,
        relevance=20,
        quality=30,
        is_news=False,
        semantic_key="generic-ai-ad",
    )

    first = EventAggregator(database, definition()).process_scan(first_scan)

    assert first.kept_count == 1
    assert first.duplicate_count == 1
    assert first.rejected_count == 1
    assert first.event_count == 1
    first_rows = database.observations_for_scan(first_scan)
    assert sum(row.is_report_eligible for row in first_rows) == 1
    rejected = next(row for row in first_rows if row.tweet_id == "low-quality")
    assert rejected.processing_status == "rejected"
    event = database.active_events()[0]
    assert event.observation_count == 2

    second_scan = database.create_scan(lookback_hours=24, keyword_top_n=30, ai_enabled=True)
    save_enriched(
        database,
        second_scan,
        "tweet-a",
        likes=150,
        relevance=80,
        quality=70,
        is_news=True,
        semantic_key="openai-launch-gpt-6",
    )
    second = EventAggregator(database, definition()).process_scan(second_scan)

    assert second.event_count == 1
    assert second.new_event_count == 0
    assert second.duplicate_count == 1
    second_row = database.observations_for_scan(second_scan)[0]
    assert second_row.processing_status == "duplicate"
    assert second_row.duplicate_kind == "exact_tweet"
    assert second_row.event_id == event.id
    assert database.active_events()[0].observation_count == 3

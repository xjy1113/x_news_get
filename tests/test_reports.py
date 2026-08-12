import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from x_news_get.models import Tweet, TweetAIEnrichment
from x_news_get.processing import EventAggregator
from x_news_get.reports import generate_daily_report, render_telegram
from x_news_get.scanner_config import ScanDefinition
from x_news_get.storage.database import Database, ObservationInput


def add_event_candidate(
    database: Database,
    scan_id: int,
    *,
    tweet_id: str,
    published_at: datetime,
    semantic_key: str,
) -> None:
    tweet = Tweet(
        tweet_id=tweet_id,
        author_handle="AILab",
        created_at=published_at,
        text=f"News {semantic_key}",
        tweet_url=f"https://x.com/AILab/status/{tweet_id}",
        source_type="search",
        source_key="AI",
    )
    database.save_observations(
        scan_id,
        [
            ObservationInput(
                tweet=tweet,
                source_types={"search"},
                source_keys={"AI"},
                keyword_hot_rank=1,
                engagement_score=100.0,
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
                summary_cn=f"新闻摘要 {semantic_key}",
                category="industry",
                relevance_score=90,
                quality_score=85,
                is_ai_news=True,
                semantic_key=semantic_key,
            )
        ],
        model="test-model",
    )


def test_report_uses_published_time_window_and_writes_three_formats(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    database = Database(f"sqlite:///{tmp_path / 'report.db'}")
    database.create_schema()
    scan_id = database.create_scan(lookback_hours=48, keyword_top_n=30, ai_enabled=True)
    add_event_candidate(
        database,
        scan_id,
        tweet_id="recent",
        published_at=now - timedelta(hours=2),
        semantic_key="lab-recent-news",
    )
    add_event_candidate(
        database,
        scan_id,
        tweet_id="old",
        published_at=now - timedelta(hours=25),
        semantic_key="lab-old-news",
    )
    definition = ScanDefinition(accounts=["OpenAI"], keywords=["AI"])
    EventAggregator(database, definition).process_scan(scan_id)

    generated = generate_daily_report(
        database,
        output_dir=tmp_path / "reports",
        hours=24,
        limit=30,
        now=now,
    )

    assert generated.report.item_count == 1
    assert generated.report.items[0].event_id is not None
    assert set(generated.files) == {"markdown", "json", "html"}
    markdown = generated.files["markdown"].read_text(encoding="utf-8")
    assert "新闻摘要 lab-recent-news" in markdown
    assert "lab-old-news" not in markdown
    payload = json.loads(generated.files["json"].read_text(encoding="utf-8"))
    assert payload["hours"] == 24
    assert payload["item_count"] == 1
    assert "<!doctype html>" in generated.files["html"].read_text(encoding="utf-8")
    assert "AI 新闻日报" in render_telegram(generated.report)

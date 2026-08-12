from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    create_engine,
    inspect,
    select,
    text,
)
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from x_news_get.models import FetchResult, Tweet, TweetAIEnrichment, TweetMetrics


def utc_now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class ScanRunRow(Base):
    __tablename__ = "scan_runs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(32), index=True)
    lookback_hours: Mapped[int] = mapped_column(Integer)
    keyword_top_n: Mapped[int] = mapped_column(Integer)
    source_success_count: Mapped[int] = mapped_column(Integer, default=0)
    source_failure_count: Mapped[int] = mapped_column(Integer, default=0)
    observation_count: Mapped[int] = mapped_column(Integer, default=0)
    ai_status: Mapped[str] = mapped_column(String(32), default="disabled")
    ai_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    kept_count: Mapped[int] = mapped_column(Integer, default=0)
    rejected_count: Mapped[int] = mapped_column(Integer, default=0)
    duplicate_count: Mapped[int] = mapped_column(Integer, default=0)
    event_count: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)


class SourceScanRow(Base):
    __tablename__ = "source_scans"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    scan_id: Mapped[int] = mapped_column(ForeignKey("scan_runs.id"), index=True)
    source_type: Mapped[str] = mapped_column(String(16), index=True)
    source_key: Mapped[str] = mapped_column(String(255), index=True)
    status: Mapped[str] = mapped_column(String(16))
    pages_fetched: Mapped[int] = mapped_column(Integer, default=0)
    candidates_received: Mapped[int] = mapped_column(Integer, default=0)
    retained_count: Mapped[int] = mapped_column(Integer, default=0)
    selected_count: Mapped[int] = mapped_column(Integer, default=0)
    quota_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quota_remaining: Mapped[int | None] = mapped_column(Integer, nullable=True)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TweetObservationRow(Base):
    __tablename__ = "tweet_observations"
    __table_args__ = (
        Index("ix_tweet_observations_scan_tweet", "scan_id", "tweet_id"),
        Index("ix_tweet_observations_published_at", "published_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    scan_id: Mapped[int] = mapped_column(ForeignKey("scan_runs.id"), index=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    tweet_id: Mapped[str] = mapped_column(String(64), index=True)
    source_types: Mapped[list[str]] = mapped_column(JSON)
    source_keys: Mapped[list[str]] = mapped_column(JSON)
    keyword_hot_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    engagement_score: Mapped[float] = mapped_column(Float)

    publisher_handle: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    publisher_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    publisher_followers: Mapped[int | None] = mapped_column(Integer, nullable=True)
    publisher_verified: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    content: Mapped[str] = mapped_column(Text)
    content_summary: Mapped[str] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(String(32), nullable=True)

    likes: Mapped[int] = mapped_column(Integer, default=0)
    retweets: Mapped[int] = mapped_column(Integer, default=0)
    replies: Mapped[int] = mapped_column(Integer, default=0)
    quotes: Mapped[int] = mapped_column(Integer, default=0)
    bookmarks: Mapped[int] = mapped_column(Integer, default=0)
    views: Mapped[int] = mapped_column(Integer, default=0)

    tweet_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    related_links: Mapped[list[str]] = mapped_column(JSON, default=list)
    media_links: Mapped[list[str]] = mapped_column(JSON, default=list)
    tweet_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_promoted: Mapped[bool] = mapped_column(Boolean, default=False)
    conversation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    in_reply_to_tweet_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    in_reply_to_handle: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_reply: Mapped[bool] = mapped_column(Boolean, default=False)

    ai_status: Mapped[str] = mapped_column(String(32), default="disabled")
    ai_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ai_processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ai_relevance_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ai_quality_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ai_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ai_is_news: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    ai_semantic_key: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    ai_reject_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    processing_status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    filter_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    duplicate_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    canonical_observation_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    event_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    is_report_eligible: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    semantic_match_score: Mapped[float | None] = mapped_column(Float, nullable=True)

    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class NewsEventRow(Base):
    __tablename__ = "news_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    event_key: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(255))
    summary: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(32), index=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    primary_observation_id: Mapped[int] = mapped_column(Integer)
    observation_count: Mapped[int] = mapped_column(Integer, default=1)
    max_relevance_score: Mapped[int] = mapped_column(Integer, default=0)
    max_quality_score: Mapped[int] = mapped_column(Integer, default=0)
    max_engagement_score: Mapped[float] = mapped_column(Float, default=0.0)
    source_keys: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)


class EventAliasRow(Base):
    __tablename__ = "event_aliases"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("news_events.id"), index=True)
    alias_key: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AssistantSessionRow(Base):
    __tablename__ = "assistant_sessions"

    chat_id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AssistantMemoryRow(Base):
    __tablename__ = "assistant_memories"

    chat_id: Mapped[int] = mapped_column(primary_key=True)
    memory_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    memory_value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class DailyReportPreferenceRow(Base):
    __tablename__ = "daily_report_preferences"

    chat_id: Mapped[int] = mapped_column(primary_key=True)
    daily_enabled: Mapped[bool] = mapped_column(Boolean)
    daily_time: Mapped[str] = mapped_column(String(5))
    timezone_name: Mapped[str] = mapped_column(String(64))
    report_limit: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ObservationInput:
    def __init__(
        self,
        *,
        tweet: Tweet,
        source_types: set[str],
        source_keys: set[str],
        keyword_hot_rank: int | None,
        engagement_score: float,
        content_summary: str,
    ) -> None:
        self.tweet = tweet
        self.source_types = source_types
        self.source_keys = source_keys
        self.keyword_hot_rank = keyword_hot_rank
        self.engagement_score = engagement_score
        self.content_summary = content_summary


class Database:
    """SQLite/SQLAlchemy persistence for immutable scan observations."""

    def __init__(self, database_url: str) -> None:
        self._prepare_sqlite_directory(database_url)
        self.engine: Engine = create_engine(database_url)
        self._session_factory = sessionmaker(self.engine, expire_on_commit=False)

    @staticmethod
    def _prepare_sqlite_directory(database_url: str) -> None:
        url = make_url(database_url)
        if url.drivername.startswith("sqlite") and url.database not in {None, "", ":memory:"}:
            Path(url.database).expanduser().parent.mkdir(parents=True, exist_ok=True)

    def create_schema(self) -> None:
        self._migrate_existing_sqlite_columns()
        Base.metadata.create_all(self.engine)

    def _migrate_existing_sqlite_columns(self) -> None:
        if not self.engine.url.drivername.startswith("sqlite"):
            return
        existing_tables = set(inspect(self.engine).get_table_names())
        migrations: dict[str, list[tuple[str, str]]] = {
            "scan_runs": [
                ("kept_count", "INTEGER NOT NULL DEFAULT 0"),
                ("rejected_count", "INTEGER NOT NULL DEFAULT 0"),
                ("duplicate_count", "INTEGER NOT NULL DEFAULT 0"),
                ("event_count", "INTEGER NOT NULL DEFAULT 0"),
            ],
            "tweet_observations": [
                ("processing_status", "VARCHAR(32) NOT NULL DEFAULT 'unprocessed'"),
                ("filter_reason", "TEXT"),
                ("duplicate_kind", "VARCHAR(32)"),
                ("canonical_observation_id", "INTEGER"),
                ("event_id", "INTEGER"),
                ("is_report_eligible", "BOOLEAN NOT NULL DEFAULT 0"),
                ("semantic_match_score", "FLOAT"),
            ],
        }
        with self.engine.begin() as connection:
            for table_name, columns in migrations.items():
                if table_name not in existing_tables:
                    continue
                existing_columns = {
                    column["name"] for column in inspect(self.engine).get_columns(table_name)
                }
                for column_name, sql_type in columns:
                    if column_name not in existing_columns:
                        connection.execute(
                            text(
                                f'ALTER TABLE "{table_name}" ADD COLUMN "{column_name}" {sql_type}'
                            )
                        )

    def create_scan(self, *, lookback_hours: int, keyword_top_n: int, ai_enabled: bool) -> int:
        with self._session_factory.begin() as session:
            row = ScanRunRow(
                started_at=utc_now(),
                status="running",
                lookback_hours=lookback_hours,
                keyword_top_n=keyword_top_n,
                ai_status="pending" if ai_enabled else "disabled",
            )
            session.add(row)
            session.flush()
            return row.id

    def save_source_success(self, scan_id: int, result: FetchResult, selected_count: int) -> None:
        with self._session_factory.begin() as session:
            session.add(
                SourceScanRow(
                    scan_id=scan_id,
                    source_type=result.source_type,
                    source_key=result.source_key,
                    status="success",
                    pages_fetched=result.pages_fetched,
                    candidates_received=result.candidates_received,
                    retained_count=len(result.tweets),
                    selected_count=selected_count,
                    quota_limit=result.rate_limit.quota_limit,
                    quota_remaining=result.rate_limit.quota_remaining,
                    warnings=result.warnings,
                    completed_at=utc_now(),
                )
            )

    def save_source_failure(
        self,
        scan_id: int,
        *,
        source_type: str,
        source_key: str,
        error: str,
    ) -> None:
        with self._session_factory.begin() as session:
            session.add(
                SourceScanRow(
                    scan_id=scan_id,
                    source_type=source_type,
                    source_key=source_key,
                    status="failure",
                    error=error[:2000],
                    completed_at=utc_now(),
                )
            )

    def save_observations(
        self,
        scan_id: int,
        observations: Iterable[ObservationInput],
        *,
        ai_enabled: bool,
    ) -> None:
        observed_at = utc_now()
        with self._session_factory.begin() as session:
            for item in observations:
                tweet = item.tweet
                session.add(
                    TweetObservationRow(
                        scan_id=scan_id,
                        observed_at=observed_at,
                        tweet_id=tweet.tweet_id,
                        source_types=sorted(item.source_types),
                        source_keys=sorted(item.source_keys),
                        keyword_hot_rank=item.keyword_hot_rank,
                        engagement_score=item.engagement_score,
                        publisher_handle=tweet.author_handle,
                        publisher_name=tweet.author_name,
                        publisher_followers=tweet.author_followers,
                        publisher_verified=tweet.author_verified,
                        published_at=tweet.created_at,
                        content=tweet.text,
                        content_summary=item.content_summary,
                        language=tweet.language,
                        likes=tweet.metrics.likes,
                        retweets=tweet.metrics.retweets,
                        replies=tweet.metrics.replies,
                        quotes=tweet.metrics.quotes,
                        bookmarks=tweet.metrics.bookmarks,
                        views=tweet.metrics.views,
                        tweet_url=tweet.tweet_url,
                        related_links=tweet.external_links,
                        media_links=tweet.media_urls,
                        tweet_type=tweet.tweet_type,
                        is_promoted=tweet.is_promoted,
                        conversation_id=tweet.conversation_id,
                        in_reply_to_tweet_id=tweet.in_reply_to_tweet_id,
                        in_reply_to_handle=tweet.in_reply_to_handle,
                        is_reply=tweet.is_reply,
                        ai_status="pending" if ai_enabled else "disabled",
                        processing_status="pending" if ai_enabled else "unprocessed",
                        raw_payload=tweet.raw,
                    )
                )

    def apply_ai_enrichments(
        self,
        scan_id: int,
        enrichments: Iterable[TweetAIEnrichment],
        *,
        model: str,
    ) -> None:
        processed_at = utc_now()
        with self._session_factory.begin() as session:
            for item in enrichments:
                rows = session.scalars(
                    select(TweetObservationRow).where(
                        TweetObservationRow.scan_id == scan_id,
                        TweetObservationRow.tweet_id == item.tweet_id,
                    )
                )
                for row in rows:
                    row.content_summary = item.summary_cn
                    row.ai_status = "complete"
                    row.ai_model = model
                    row.ai_processed_at = processed_at
                    row.ai_relevance_score = item.relevance_score
                    row.ai_quality_score = item.quality_score
                    row.ai_category = item.category
                    row.ai_is_news = item.is_ai_news
                    row.ai_semantic_key = item.semantic_key
                    row.ai_reject_reason = item.reject_reason
                    row.ai_error = None
                    row.filter_reason = None
                    if row.processing_status in {"error", "unprocessed"}:
                        row.processing_status = "pending"

    def mark_ai_error(self, scan_id: int, tweet_ids: Iterable[str], error: str) -> None:
        safe_error = error[:2000]
        with self._session_factory.begin() as session:
            rows = session.scalars(
                select(TweetObservationRow).where(
                    TweetObservationRow.scan_id == scan_id,
                    TweetObservationRow.tweet_id.in_(list(tweet_ids)),
                )
            )
            for row in rows:
                row.ai_status = "error"
                row.ai_error = safe_error
                row.processing_status = "error"
                row.filter_reason = safe_error

    def finish_scan(
        self,
        scan_id: int,
        *,
        status: str,
        source_success_count: int,
        source_failure_count: int,
        observation_count: int,
        ai_status: str,
        ai_cost_usd: float | None = None,
        kept_count: int = 0,
        rejected_count: int = 0,
        duplicate_count: int = 0,
        event_count: int = 0,
        message: str | None = None,
    ) -> None:
        with self._session_factory.begin() as session:
            row = session.get(ScanRunRow, scan_id)
            if row is None:
                raise ValueError(f"unknown scan id: {scan_id}")
            row.completed_at = utc_now()
            row.status = status
            row.source_success_count = source_success_count
            row.source_failure_count = source_failure_count
            row.observation_count = observation_count
            row.ai_status = ai_status
            row.ai_cost_usd = ai_cost_usd
            row.kept_count = kept_count
            row.rejected_count = rejected_count
            row.duplicate_count = duplicate_count
            row.event_count = event_count
            row.message = message

    def update_scan_processing(
        self,
        scan_id: int,
        *,
        ai_status: str,
        kept_count: int,
        rejected_count: int,
        duplicate_count: int,
        event_count: int,
        ai_cost_usd: float | None = None,
        message: str | None = None,
    ) -> None:
        with self._session_factory.begin() as session:
            row = session.get(ScanRunRow, scan_id)
            if row is None:
                raise ValueError(f"unknown scan id: {scan_id}")
            row.ai_status = ai_status
            row.kept_count = kept_count
            row.rejected_count = rejected_count
            row.duplicate_count = duplicate_count
            row.event_count = event_count
            if ai_cost_usd is not None:
                row.ai_cost_usd = ai_cost_usd
            row.message = message[:2000] if message else None

    def latest_quota_remaining(self) -> int | None:
        with self._session_factory() as session:
            return session.scalar(
                select(SourceScanRow.quota_remaining)
                .where(SourceScanRow.quota_remaining.is_not(None))
                .order_by(SourceScanRow.id.desc())
                .limit(1)
            )

    def get_scan(self, scan_id: int) -> ScanRunRow | None:
        with self._session_factory() as session:
            return session.get(ScanRunRow, scan_id)

    def latest_scan(self) -> ScanRunRow | None:
        with self._session_factory() as session:
            return session.scalar(select(ScanRunRow).order_by(ScanRunRow.id.desc()).limit(1))

    def observations_for_scan(self, scan_id: int) -> list[TweetObservationRow]:
        with self._session_factory() as session:
            return list(
                session.scalars(
                    select(TweetObservationRow)
                    .where(TweetObservationRow.scan_id == scan_id)
                    .order_by(TweetObservationRow.id)
                )
            )

    def tweets_for_scan(
        self,
        scan_id: int,
        tweet_ids: set[str] | None = None,
    ) -> list[Tweet]:
        rows = self.observations_for_scan(scan_id)
        tweets: list[Tweet] = []
        for row in rows:
            if tweet_ids is not None and row.tweet_id not in tweet_ids:
                continue
            source_type: Literal["search", "timeline"] = (
                "search" if "search" in row.source_types else "timeline"
            )
            source_key = row.source_keys[0] if row.source_keys else "unknown"
            tweets.append(
                Tweet(
                    tweet_id=row.tweet_id,
                    author_handle=row.publisher_handle,
                    author_name=row.publisher_name,
                    author_followers=row.publisher_followers,
                    author_verified=row.publisher_verified,
                    created_at=row.published_at,
                    text=row.content,
                    language=row.language,
                    metrics=TweetMetrics(
                        likes=row.likes,
                        retweets=row.retweets,
                        replies=row.replies,
                        quotes=row.quotes,
                        bookmarks=row.bookmarks,
                        views=row.views,
                    ),
                    tweet_url=row.tweet_url,
                    external_links=row.related_links,
                    media_urls=row.media_links,
                    tweet_type=row.tweet_type,
                    is_promoted=row.is_promoted,
                    conversation_id=row.conversation_id,
                    in_reply_to_tweet_id=row.in_reply_to_tweet_id,
                    in_reply_to_handle=row.in_reply_to_handle,
                    is_reply=row.is_reply,
                    source_type=source_type,
                    source_key=source_key,
                    raw=row.raw_payload,
                )
            )
        return tweets

    def active_events(self, limit: int = 100) -> list[NewsEventRow]:
        with self._session_factory() as session:
            return list(
                session.scalars(
                    select(NewsEventRow)
                    .where(NewsEventRow.status == "active")
                    .order_by(NewsEventRow.last_seen_at.desc())
                    .limit(limit)
                )
            )

    def source_scans_for_scan(self, scan_id: int) -> list[SourceScanRow]:
        with self._session_factory() as session:
            return list(
                session.scalars(
                    select(SourceScanRow)
                    .where(SourceScanRow.scan_id == scan_id)
                    .order_by(SourceScanRow.id)
                )
            )

    def source_errors_for_scan(self, scan_id: int) -> list[str]:
        return [
            row.error
            for row in self.source_scans_for_scan(scan_id)
            if row.error is not None and row.error.strip()
        ]

    def get_assistant_session(self, chat_id: int) -> str | None:
        with self._session_factory() as session:
            row = session.get(AssistantSessionRow, chat_id)
            return row.session_id if row else None

    def set_assistant_session(self, chat_id: int, session_id: str) -> None:
        with self._session_factory.begin() as session:
            row = session.get(AssistantSessionRow, chat_id)
            if row is None:
                session.add(AssistantSessionRow(chat_id=chat_id, session_id=session_id))
                return
            row.session_id = session_id
            row.updated_at = utc_now()

    def delete_assistant_session(self, chat_id: int) -> None:
        with self._session_factory.begin() as session:
            row = session.get(AssistantSessionRow, chat_id)
            if row is not None:
                session.delete(row)

    def upsert_assistant_memory(self, chat_id: int, key: str, value: str) -> None:
        with self._session_factory.begin() as session:
            row = session.get(AssistantMemoryRow, (chat_id, key))
            if row is None:
                session.add(
                    AssistantMemoryRow(
                        chat_id=chat_id,
                        memory_key=key,
                        memory_value=value,
                    )
                )
                return
            row.memory_value = value
            row.updated_at = utc_now()

    def assistant_memories(self, chat_id: int, limit: int = 50) -> list[AssistantMemoryRow]:
        with self._session_factory() as session:
            return list(
                session.scalars(
                    select(AssistantMemoryRow)
                    .where(AssistantMemoryRow.chat_id == chat_id)
                    .order_by(AssistantMemoryRow.updated_at.desc())
                    .limit(limit)
                )
            )

    def delete_assistant_memory(self, chat_id: int, key: str) -> bool:
        with self._session_factory.begin() as session:
            row = session.get(AssistantMemoryRow, (chat_id, key))
            if row is None:
                return False
            session.delete(row)
            return True

    def daily_report_preferences(
        self,
        chat_id: int,
        *,
        default_enabled: bool,
        default_time: str,
        default_timezone: str,
        default_limit: int,
    ) -> DailyReportPreferenceRow:
        with self._session_factory.begin() as session:
            row = session.get(DailyReportPreferenceRow, chat_id)
            if row is None:
                row = DailyReportPreferenceRow(
                    chat_id=chat_id,
                    daily_enabled=default_enabled,
                    daily_time=default_time,
                    timezone_name=default_timezone,
                    report_limit=default_limit,
                )
                session.add(row)
                session.flush()
            session.expunge(row)
            return row

    def update_daily_report_preferences(
        self,
        chat_id: int,
        *,
        default_enabled: bool,
        default_time: str,
        default_timezone: str,
        default_limit: int,
        enabled: bool | None = None,
        daily_time: str | None = None,
        report_limit: int | None = None,
    ) -> DailyReportPreferenceRow:
        self.daily_report_preferences(
            chat_id,
            default_enabled=default_enabled,
            default_time=default_time,
            default_timezone=default_timezone,
            default_limit=default_limit,
        )
        with self._session_factory.begin() as session:
            row = session.get(DailyReportPreferenceRow, chat_id)
            assert row is not None
            if enabled is not None:
                row.daily_enabled = enabled
            if daily_time is not None:
                row.daily_time = daily_time
            if report_limit is not None:
                row.report_limit = report_limit
            row.updated_at = utc_now()
            session.flush()
            session.expunge(row)
            return row


def session_for(engine: Engine) -> Session:
    """Expose a typed session helper for diagnostics and migrations."""
    return Session(engine)

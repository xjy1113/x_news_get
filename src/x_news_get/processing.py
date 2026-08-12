from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session

from x_news_get.scanner_config import ScanDefinition
from x_news_get.storage.database import (
    Database,
    EventAliasRow,
    NewsEventRow,
    TweetObservationRow,
)

_KEY_SEPARATOR = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)
_TEXT_SPACE = re.compile(r"\s+")


@dataclass(slots=True)
class ProcessingSummary:
    kept_count: int
    rejected_count: int
    duplicate_count: int
    error_count: int
    event_count: int
    new_event_count: int


def normalize_semantic_key(value: str) -> str:
    normalized = _KEY_SEPARATOR.sub("-", value.casefold()).strip("-_")
    return normalized[:160]


def normalize_content(value: str) -> str:
    return _TEXT_SPACE.sub(" ", value).strip().casefold()


class EventAggregator:
    """Filter enriched observations, deduplicate them, and maintain canonical events."""

    def __init__(self, database: Database, definition: ScanDefinition) -> None:
        self.database = database
        self.definition = definition

    def process_scan(self, scan_id: int) -> ProcessingSummary:
        with Session(self.database.engine, expire_on_commit=False) as session, session.begin():
            rows = list(
                session.scalars(
                    select(TweetObservationRow)
                    .where(TweetObservationRow.scan_id == scan_id)
                    .order_by(TweetObservationRow.id)
                )
            )
            rows_to_process = [
                row
                for row in rows
                if row.event_id is None
                and row.processing_status not in {"kept", "rejected", "duplicate"}
            ]

            recent_events, alias_map, primary_map = self._load_recent_events(session)
            new_event_count = 0

            for row in rows_to_process:
                rejection = self._rejection_reason(row)
                if rejection is not None:
                    row.processing_status = "error" if row.ai_status == "error" else "rejected"
                    row.filter_reason = rejection
                    row.is_report_eligible = False
                    continue

                semantic_key = normalize_semantic_key(row.ai_semantic_key or "")
                if not semantic_key:
                    semantic_key = f"tweet-{row.tweet_id}"

                event, match_kind, match_score = self._find_exact_tweet_event(session, row)
                if event is None:
                    event, match_kind, match_score = self._find_semantic_event(
                        row,
                        semantic_key,
                        recent_events,
                        alias_map,
                        primary_map,
                    )

                if event is None:
                    event = self._create_event(session, row, semantic_key)
                    new_event_count += 1
                    recent_events[event.id] = event
                    primary_map[event.id] = row
                    alias = EventAliasRow(
                        event_id=event.id,
                        alias_key=semantic_key,
                        first_seen_at=row.observed_at,
                        last_seen_at=row.observed_at,
                    )
                    session.add(alias)
                    alias_map[semantic_key] = event
                    row.event_id = event.id
                    row.processing_status = "kept"
                    row.canonical_observation_id = row.id
                    row.is_report_eligible = True
                    row.semantic_match_score = 100.0
                    continue

                row.event_id = event.id
                row.duplicate_kind = match_kind
                row.semantic_match_score = match_score
                self._update_event_aggregate(event, row)
                if semantic_key not in alias_map:
                    session.add(
                        EventAliasRow(
                            event_id=event.id,
                            alias_key=semantic_key,
                            first_seen_at=row.observed_at,
                            last_seen_at=row.observed_at,
                        )
                    )
                    alias_map[semantic_key] = event

                current_primary = primary_map.get(event.id) or session.get(
                    TweetObservationRow, event.primary_observation_id
                )
                if current_primary is None or self._is_better_primary(row, current_primary):
                    self._replace_primary(session, event, row)
                    primary_map[event.id] = row
                else:
                    row.processing_status = "duplicate"
                    row.canonical_observation_id = current_primary.id
                    row.is_report_eligible = False

            session.flush()
            statuses = [row.processing_status for row in rows]
            event_ids = {row.event_id for row in rows if row.event_id is not None}
            return ProcessingSummary(
                kept_count=statuses.count("kept"),
                rejected_count=statuses.count("rejected"),
                duplicate_count=statuses.count("duplicate"),
                error_count=statuses.count("error"),
                event_count=len(event_ids),
                new_event_count=new_event_count,
            )

    def _load_recent_events(
        self,
        session: Session,
    ) -> tuple[
        dict[int, NewsEventRow],
        dict[str, NewsEventRow],
        dict[int, TweetObservationRow],
    ]:
        cutoff = datetime.now(UTC) - timedelta(days=self.definition.event_window_days)
        events = list(
            session.scalars(
                select(NewsEventRow).where(
                    NewsEventRow.status == "active",
                    NewsEventRow.last_seen_at >= cutoff,
                )
            )
        )
        event_map = {event.id: event for event in events}
        aliases = list(session.scalars(select(EventAliasRow)))
        alias_map: dict[str, NewsEventRow] = {}
        for alias in aliases:
            event = event_map.get(alias.event_id) or session.get(NewsEventRow, alias.event_id)
            if event is not None and event.status == "active":
                alias_map[alias.alias_key] = event
        primary_ids = [event.primary_observation_id for event in events]
        if not primary_ids:
            return event_map, alias_map, {}
        primaries = list(
            session.scalars(
                select(TweetObservationRow).where(TweetObservationRow.id.in_(primary_ids))
            )
        )
        return event_map, alias_map, {row.event_id: row for row in primaries if row.event_id}

    def _rejection_reason(self, row: TweetObservationRow) -> str | None:
        if row.ai_status != "complete":
            return row.ai_error or "LLM processing did not complete"
        if row.is_promoted:
            return "promoted content"
        if row.ai_is_news is not True:
            return row.ai_reject_reason or "LLM marked this content as not AI news"
        if (row.ai_relevance_score or 0) < self.definition.min_ai_relevance_score:
            return (
                f"AI relevance score {row.ai_relevance_score or 0} is below "
                f"{self.definition.min_ai_relevance_score}"
            )
        if (row.ai_quality_score or 0) < self.definition.min_ai_quality_score:
            return (
                f"quality score {row.ai_quality_score or 0} is below "
                f"{self.definition.min_ai_quality_score}"
            )
        return None

    @staticmethod
    def _find_exact_tweet_event(
        session: Session,
        row: TweetObservationRow,
    ) -> tuple[NewsEventRow | None, str | None, float | None]:
        previous = session.scalar(
            select(TweetObservationRow)
            .where(
                TweetObservationRow.tweet_id == row.tweet_id,
                TweetObservationRow.id != row.id,
                TweetObservationRow.event_id.is_not(None),
                TweetObservationRow.processing_status.in_({"kept", "duplicate"}),
            )
            .order_by(TweetObservationRow.id.desc())
            .limit(1)
        )
        if previous is None or previous.event_id is None:
            return None, None, None
        return session.get(NewsEventRow, previous.event_id), "exact_tweet", 100.0

    def _find_semantic_event(
        self,
        row: TweetObservationRow,
        semantic_key: str,
        events: dict[int, NewsEventRow],
        aliases: dict[str, NewsEventRow],
        primaries: dict[int, TweetObservationRow],
    ) -> tuple[NewsEventRow | None, str | None, float | None]:
        exact = aliases.get(semantic_key)
        if exact is not None:
            return exact, "semantic_key", 100.0

        best_event: NewsEventRow | None = None
        best_score = 0.0
        for alias_key, event in aliases.items():
            if event.id not in events:
                continue
            if event.category != row.ai_category:
                continue
            score = float(fuzz.ratio(semantic_key, alias_key))
            if score >= self.definition.semantic_similarity_threshold and score > best_score:
                best_event = event
                best_score = score
        if best_event is not None:
            return best_event, "semantic_key_fuzzy", best_score

        content = normalize_content(row.content)
        for event_id, primary in primaries.items():
            content_event = events.get(event_id)
            if content_event is None or content_event.category != row.ai_category:
                continue
            score = float(fuzz.ratio(content, normalize_content(primary.content)))
            if score >= self.definition.content_similarity_threshold and score > best_score:
                best_event = content_event
                best_score = score
        if best_event is not None:
            return best_event, "content_fuzzy", best_score
        return None, None, None

    @staticmethod
    def _create_event(
        session: Session,
        row: TweetObservationRow,
        semantic_key: str,
    ) -> NewsEventRow:
        event = NewsEventRow(
            event_key=semantic_key,
            title=row.content_summary[:255],
            summary=row.content_summary,
            category=row.ai_category or "other",
            first_seen_at=row.observed_at,
            last_seen_at=row.observed_at,
            primary_observation_id=row.id,
            observation_count=1,
            max_relevance_score=row.ai_relevance_score or 0,
            max_quality_score=row.ai_quality_score or 0,
            max_engagement_score=row.engagement_score,
            source_keys=sorted(set(row.source_keys)),
        )
        session.add(event)
        session.flush()
        return event

    @staticmethod
    def _update_event_aggregate(event: NewsEventRow, row: TweetObservationRow) -> None:
        event.first_seen_at = min(event.first_seen_at, row.observed_at)
        event.last_seen_at = max(event.last_seen_at, row.observed_at)
        event.observation_count += 1
        event.max_relevance_score = max(event.max_relevance_score, row.ai_relevance_score or 0)
        event.max_quality_score = max(event.max_quality_score, row.ai_quality_score or 0)
        event.max_engagement_score = max(event.max_engagement_score, row.engagement_score)
        event.source_keys = sorted(set(event.source_keys) | set(row.source_keys))

    @staticmethod
    def _is_better_primary(
        candidate: TweetObservationRow,
        current: TweetObservationRow,
    ) -> bool:
        candidate_score = (
            candidate.ai_quality_score or 0,
            candidate.ai_relevance_score or 0,
            int(bool(candidate.publisher_verified)),
            candidate.engagement_score,
            candidate.id,
        )
        current_score = (
            current.ai_quality_score or 0,
            current.ai_relevance_score or 0,
            int(bool(current.publisher_verified)),
            current.engagement_score,
            current.id,
        )
        return candidate_score > current_score

    @staticmethod
    def _replace_primary(
        session: Session,
        event: NewsEventRow,
        new_primary: TweetObservationRow,
    ) -> None:
        event_rows = list(
            session.scalars(
                select(TweetObservationRow).where(TweetObservationRow.event_id == event.id)
            )
        )
        for event_row in event_rows:
            if event_row.id == new_primary.id:
                continue
            event_row.processing_status = "duplicate"
            event_row.duplicate_kind = event_row.duplicate_kind or "semantic_event"
            event_row.canonical_observation_id = new_primary.id
            event_row.is_report_eligible = False
        new_primary.processing_status = "kept"
        new_primary.canonical_observation_id = new_primary.id
        new_primary.is_report_eligible = True
        event.primary_observation_id = new_primary.id
        event.title = new_primary.content_summary[:255]
        event.summary = new_primary.content_summary
        event.category = new_primary.ai_category or "other"

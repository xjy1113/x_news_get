from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from x_news_get.ai.types import TweetProcessor
from x_news_get.models import FetchResult, Tweet
from x_news_get.processing import EventAggregator, ProcessingSummary
from x_news_get.scanner_config import ScanDefinition
from x_news_get.storage.database import Database, ObservationInput

_WHITESPACE = re.compile(r"\s+")


class CollectorProtocol(Protocol):
    async def collect_search(
        self,
        query: str,
        *,
        lookback_hours: int,
        max_pages: int,
        search_type: str = "Latest",
        now: datetime | None = None,
    ) -> FetchResult: ...

    async def collect_timeline(
        self,
        screen_name: str,
        *,
        lookback_hours: int,
        max_pages: int,
        rest_id: str | None = None,
        now: datetime | None = None,
    ) -> FetchResult: ...


@dataclass(slots=True)
class ScanSummary:
    scan_id: int
    status: str
    source_success_count: int
    source_failure_count: int
    observation_count: int
    account_observation_count: int
    keyword_hot_count: int
    quota_remaining: int | None
    ai_status: str
    kept_count: int = 0
    rejected_count: int = 0
    duplicate_count: int = 0
    event_count: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ExistingScanProcessingResult:
    scan_id: int
    ai_status: str
    processing: ProcessingSummary
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Candidate:
    tweet: Tweet
    source_types: set[str] = field(default_factory=set)
    source_keys: set[str] = field(default_factory=set)
    keyword_hot_rank: int | None = None


def engagement_score(tweet: Tweet) -> float:
    """Stable local ranking; X's own Top search remains the first candidate filter."""
    metrics = tweet.metrics
    return float(
        metrics.likes
        + metrics.retweets * 2.0
        + metrics.replies * 1.5
        + metrics.quotes * 2.0
        + metrics.bookmarks * 0.5
        + math.log1p(max(metrics.views, 0)) * 10.0
    )


def extractive_summary(text: str, limit: int = 180) -> str:
    normalized = _WHITESPACE.sub(" ", text).strip()
    if len(normalized) <= limit:
        return normalized
    return normalized[: limit - 1].rstrip() + "…"


class ScanCoordinator:
    """Collect, rank, persist, then optionally enrich one complete scan."""

    def __init__(
        self,
        *,
        collector: CollectorProtocol,
        database: Database,
        definition: ScanDefinition,
        ai_processor: TweetProcessor | None = None,
    ) -> None:
        self.collector = collector
        self.database = database
        self.definition = definition
        self.ai_processor = ai_processor

    async def run_once(self, *, force_quota: bool = False) -> ScanSummary:
        self.database.create_schema()
        scan_id = self.database.create_scan(
            lookback_hours=self.definition.lookback_hours,
            keyword_top_n=self.definition.keyword_top_n,
            ai_enabled=self.ai_processor is not None,
        )
        previous_quota = self.database.latest_quota_remaining()
        if (
            not force_quota
            and previous_quota is not None
            and previous_quota < self.definition.minimum_quota_remaining
        ):
            quota_message = (
                f"quota guard: previous remaining {previous_quota} is below "
                f"{self.definition.minimum_quota_remaining}"
            )
            self.database.finish_scan(
                scan_id,
                status="skipped_quota",
                source_success_count=0,
                source_failure_count=0,
                observation_count=0,
                ai_status="skipped",
                message=quota_message,
            )
            return ScanSummary(
                scan_id=scan_id,
                status="skipped_quota",
                source_success_count=0,
                source_failure_count=0,
                observation_count=0,
                account_observation_count=0,
                keyword_hot_count=0,
                quota_remaining=previous_quota,
                ai_status="skipped",
                errors=[quota_message],
            )

        success_count = 0
        failure_count = 0
        errors: list[str] = []
        try:
            results, failures = await self._collect_sources()
            success_count = len(results)
            failure_count = len(failures)
            errors.extend(error for _, _, error in failures)

            observations, account_count, keyword_hot_count = self._build_observations(results)
            keyword_selected_ids = {
                item.tweet.tweet_id for item in observations if item.keyword_hot_rank is not None
            }
            for result in results:
                selected_count = (
                    len(result.tweets)
                    if result.source_type == "timeline"
                    else sum(tweet.tweet_id in keyword_selected_ids for tweet in result.tweets)
                )
                self.database.save_source_success(scan_id, result, selected_count)
            for source_type, source_key, error in failures:
                self.database.save_source_failure(
                    scan_id,
                    source_type=source_type,
                    source_key=source_key,
                    error=error,
                )

            self.database.save_observations(
                scan_id,
                observations,
                ai_enabled=self.ai_processor is not None,
            )
            ai_status, ai_cost = await self._run_ai(scan_id, observations, errors)
            processing = self._postprocess(scan_id, observations)
            status = "complete" if failure_count == 0 else "partial"
            if success_count == 0:
                status = "failed"
            quota = self._minimum_quota(results)
            message = "; ".join(errors)[:2000] or None
            self.database.finish_scan(
                scan_id,
                status=status,
                source_success_count=success_count,
                source_failure_count=failure_count,
                observation_count=len(observations),
                ai_status=ai_status,
                ai_cost_usd=ai_cost,
                kept_count=processing.kept_count if processing else 0,
                rejected_count=processing.rejected_count if processing else 0,
                duplicate_count=processing.duplicate_count if processing else 0,
                event_count=processing.event_count if processing else 0,
                message=message,
            )
            return ScanSummary(
                scan_id=scan_id,
                status=status,
                source_success_count=success_count,
                source_failure_count=failure_count,
                observation_count=len(observations),
                account_observation_count=account_count,
                keyword_hot_count=keyword_hot_count,
                quota_remaining=quota,
                ai_status=ai_status,
                kept_count=processing.kept_count if processing else 0,
                rejected_count=processing.rejected_count if processing else 0,
                duplicate_count=processing.duplicate_count if processing else 0,
                event_count=processing.event_count if processing else 0,
                errors=errors,
            )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            self.database.finish_scan(
                scan_id,
                status="failed",
                source_success_count=success_count,
                source_failure_count=failure_count,
                observation_count=0,
                ai_status="failed" if self.ai_processor else "disabled",
                message=error[:2000],
            )
            raise

    async def _collect_sources(
        self,
    ) -> tuple[list[FetchResult], list[tuple[str, str, str]]]:
        semaphore = asyncio.Semaphore(self.definition.max_concurrency)

        async def guarded(
            source_type: str,
            source_key: str,
            call: Callable[[], Awaitable[FetchResult]],
        ) -> tuple[FetchResult | None, tuple[str, str, str] | None]:
            try:
                async with semaphore:
                    return await call(), None
            except Exception as exc:
                error = f"{source_type}:{source_key}: {type(exc).__name__}: {exc}"
                return None, (source_type, source_key, error)

        calls: list[Awaitable[tuple[FetchResult | None, tuple[str, str, str] | None]]] = []
        for account in self.definition.accounts:

            async def account_call(value: str = account) -> FetchResult:
                return await self.collector.collect_timeline(
                    value,
                    lookback_hours=self.definition.lookback_hours,
                    max_pages=self.definition.account_pages,
                )

            calls.append(guarded("timeline", account, account_call))

        for keyword in self.definition.keywords:

            async def keyword_call(value: str = keyword) -> FetchResult:
                return await self.collector.collect_search(
                    value,
                    lookback_hours=self.definition.lookback_hours,
                    max_pages=self.definition.keyword_pages,
                    search_type="Top",
                )

            calls.append(guarded("search", keyword, keyword_call))

        outcomes = await asyncio.gather(*calls)
        results = [result for result, _ in outcomes if result is not None]
        failures = [failure for _, failure in outcomes if failure is not None]
        return results, failures

    def _build_observations(
        self,
        results: list[FetchResult],
    ) -> tuple[list[ObservationInput], int, int]:
        account_candidates: dict[str, _Candidate] = {}
        keyword_candidates: dict[str, _Candidate] = {}

        for result in results:
            target = account_candidates if result.source_type == "timeline" else keyword_candidates
            for tweet in result.tweets:
                if result.source_type == "search" and tweet.is_promoted:
                    continue
                candidate = target.get(tweet.tweet_id)
                if candidate is None:
                    candidate = _Candidate(tweet=tweet)
                    target[tweet.tweet_id] = candidate
                elif engagement_score(tweet) > engagement_score(candidate.tweet):
                    candidate.tweet = tweet
                candidate.source_types.add(result.source_type)
                candidate.source_keys.add(result.source_key)

        ranked_keywords = sorted(
            keyword_candidates.values(),
            key=lambda candidate: (
                engagement_score(candidate.tweet),
                candidate.tweet.created_at.timestamp() if candidate.tweet.created_at else 0.0,
            ),
            reverse=True,
        )[: self.definition.keyword_top_n]
        for rank, candidate in enumerate(ranked_keywords, start=1):
            candidate.keyword_hot_rank = rank

        merged = dict(account_candidates)
        for keyword_candidate in ranked_keywords:
            existing = merged.get(keyword_candidate.tweet.tweet_id)
            if existing is None:
                merged[keyword_candidate.tweet.tweet_id] = keyword_candidate
                continue
            existing.source_types.update(keyword_candidate.source_types)
            existing.source_keys.update(keyword_candidate.source_keys)
            existing.keyword_hot_rank = keyword_candidate.keyword_hot_rank
            if engagement_score(keyword_candidate.tweet) > engagement_score(existing.tweet):
                existing.tweet = keyword_candidate.tweet

        candidates = sorted(
            merged.values(),
            key=lambda candidate: (
                candidate.keyword_hot_rank is not None,
                engagement_score(candidate.tweet),
            ),
            reverse=True,
        )
        observations = [
            ObservationInput(
                tweet=candidate.tweet,
                source_types=candidate.source_types,
                source_keys=candidate.source_keys,
                keyword_hot_rank=candidate.keyword_hot_rank,
                engagement_score=engagement_score(candidate.tweet),
                content_summary=extractive_summary(candidate.tweet.text),
            )
            for candidate in candidates
        ]
        return observations, len(account_candidates), len(ranked_keywords)

    async def _run_ai(
        self,
        scan_id: int,
        observations: list[ObservationInput],
        errors: list[str],
    ) -> tuple[str, float | None]:
        if self.ai_processor is None:
            return "disabled", None
        if not observations:
            return "complete", 0.0

        outcome = await self.ai_processor.enrich([item.tweet for item in observations])
        if outcome.items:
            self.database.apply_ai_enrichments(
                scan_id,
                outcome.items,
                model=self.ai_processor.model,
            )
        if outcome.failed_tweet_ids:
            ai_error = "; ".join(outcome.errors) or "Claude processing failed"
            self.database.mark_ai_error(scan_id, outcome.failed_tweet_ids, ai_error)
            errors.extend(f"AI: {error}" for error in outcome.errors)
        if outcome.failed_tweet_ids and outcome.items:
            return "partial", outcome.total_cost_usd
        if outcome.failed_tweet_ids:
            return "failed", outcome.total_cost_usd
        return "complete", outcome.total_cost_usd

    def _postprocess(
        self,
        scan_id: int,
        observations: list[ObservationInput],
    ) -> ProcessingSummary | None:
        if self.ai_processor is None or not observations:
            return None
        return EventAggregator(self.database, self.definition).process_scan(scan_id)

    @staticmethod
    def _minimum_quota(results: list[FetchResult]) -> int | None:
        values = [
            result.rate_limit.quota_remaining
            for result in results
            if result.rate_limit.quota_remaining is not None
        ]
        return min(values) if values else None


async def enrich_existing_scan(
    *,
    database: Database,
    definition: ScanDefinition,
    processor: TweetProcessor,
    scan_id: int,
) -> ExistingScanProcessingResult:
    database.create_schema()
    rows = database.observations_for_scan(scan_id)
    if not rows:
        raise ValueError(f"scan {scan_id} has no observations")
    needs_llm = {row.tweet_id for row in rows if row.ai_status != "complete"}
    needs_postprocessing = any(
        row.event_id is None and row.processing_status not in {"kept", "rejected", "duplicate"}
        for row in rows
    )
    if not needs_llm and not needs_postprocessing:
        raise ValueError(f"scan {scan_id} has already been post-processed")

    outcome = await processor.enrich(database.tweets_for_scan(scan_id, needs_llm))
    if outcome.items:
        database.apply_ai_enrichments(scan_id, outcome.items, model=processor.model)
    if outcome.failed_tweet_ids:
        error = "; ".join(outcome.errors) or "LLM processing failed"
        database.mark_ai_error(scan_id, outcome.failed_tweet_ids, error)

    processing = EventAggregator(database, definition).process_scan(scan_id)
    if outcome.failed_tweet_ids and outcome.items:
        ai_status = "partial"
    elif outcome.failed_tweet_ids:
        ai_status = "failed"
    else:
        ai_status = "complete"
    database.update_scan_processing(
        scan_id,
        ai_status=ai_status,
        kept_count=processing.kept_count,
        rejected_count=processing.rejected_count,
        duplicate_count=processing.duplicate_count,
        event_count=processing.event_count,
        ai_cost_usd=outcome.total_cost_usd,
        message=(
            "; ".join(database.source_errors_for_scan(scan_id) + outcome.errors)[:2000] or None
        ),
    )
    return ExistingScanProcessingResult(
        scan_id=scan_id,
        ai_status=ai_status,
        processing=processing,
        errors=outcome.errors,
    )

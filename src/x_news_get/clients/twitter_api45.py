import asyncio
import random
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal, cast

import httpx

from x_news_get.exceptions import (
    TwitterAPIAuthError,
    TwitterAPIError,
    TwitterAPIRateLimitError,
    TwitterAPIResponseError,
)
from x_news_get.models import RateLimitSnapshot, Tweet, TweetMetrics, TweetPage
from x_news_get.settings import Settings

_URL_PATTERN = re.compile(r"https?://[^\s<>\"']+")
_NUMERIC_TWEET_ID = re.compile(r"^\d+$")
_TWITTER_TIME_FORMAT = "%a %b %d %H:%M:%S %z %Y"
SourceType = Literal["search", "timeline"]


def _as_int(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(str(value).replace(",", "").strip())
    except ValueError:
        return 0


def _optional_int(value: str | None) -> int | None:
    if value is None or not value.strip():
        return None
    try:
        return int(float(value))
    except ValueError:
        return None


def _parse_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)):
        parsed = datetime.fromtimestamp(float(value), tz=UTC)
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            parsed = datetime.strptime(text, _TWITTER_TIME_FORMAT)
        except ValueError:
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _collect_entity_links(item: Mapping[str, Any], text: str) -> list[str]:
    links = {match.rstrip(".,;:!?)]}") for match in _URL_PATTERN.findall(text)}
    entities = item.get("entities")
    if isinstance(entities, Mapping):
        urls = entities.get("urls")
        if isinstance(urls, list):
            for entry in urls:
                if not isinstance(entry, Mapping):
                    continue
                for key in ("expanded_url", "unwound_url", "url"):
                    value = entry.get(key)
                    if isinstance(value, str) and value.startswith(("http://", "https://")):
                        links.add(value)
    return sorted(links)


def _collect_media_urls(media: object) -> list[str]:
    result: set[str] = set()

    def visit(value: object, inside_media: bool = False) -> None:
        if isinstance(value, Mapping):
            for key, child in value.items():
                is_media_branch = inside_media or key in {
                    "media",
                    "photo",
                    "video",
                    "animated_gif",
                    "variants",
                }
                if (
                    is_media_branch
                    and key in {"media_url_https", "media_url", "url"}
                    and isinstance(child, str)
                    and child.startswith(("http://", "https://"))
                ):
                    result.add(child)
                visit(child, is_media_branch)
        elif isinstance(value, list):
            for child in value:
                visit(child, inside_media)

    visit(media, True)
    return sorted(result)


class TwitterAPI45Client:
    """Async adapter for RapidAPI's Twitter API45 search and timeline endpoints."""

    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(settings.request_timeout_seconds),
            follow_redirects=True,
        )
        self._owns_client = http_client is None

    async def __aenter__(self) -> "TwitterAPI45Client":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: object | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def search(
        self,
        query: str,
        *,
        search_type: str = "Latest",
        cursor: str | None = None,
    ) -> TweetPage:
        params: dict[str, str] = {"query": query, "search_type": search_type}
        if cursor:
            params["cursor"] = cursor
        payload, rate_limit = await self._request_json("search.php", params)
        return self._normalize_page(
            payload,
            source_type="search",
            source_key=query,
            rate_limit=rate_limit,
        )

    async def timeline(
        self,
        screen_name: str,
        *,
        rest_id: str | None = None,
        cursor: str | None = None,
    ) -> TweetPage:
        normalized_handle = screen_name.lstrip("@")
        params: dict[str, str] = {"screenname": normalized_handle}
        if rest_id:
            params["rest_id"] = rest_id
        if cursor:
            params["cursor"] = cursor
        payload, rate_limit = await self._request_json("timeline.php", params)
        return self._normalize_page(
            payload,
            source_type="timeline",
            source_key=normalized_handle,
            rate_limit=rate_limit,
        )

    async def _request_json(
        self,
        endpoint: str,
        params: Mapping[str, str],
    ) -> tuple[dict[str, Any], RateLimitSnapshot]:
        url = f"{self._settings.twitter_api_base_url}/{endpoint}"
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-RapidAPI-Key": self._settings.rapidapi_key.get_secret_value(),
            "X-RapidAPI-Host": self._settings.rapidapi_host,
        }

        last_error: TwitterAPIError | None = None
        for attempt in range(self._settings.max_retries + 1):
            try:
                response = await self._client.get(url, params=params, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = TwitterAPIError(f"X API request failed: {type(exc).__name__}")
                if attempt >= self._settings.max_retries:
                    raise last_error from exc
                await asyncio.sleep(self._backoff_delay(attempt))
                continue

            rate_limit = self._rate_limit_from_headers(response.headers)
            if response.status_code == 200:
                try:
                    decoded = response.json()
                except ValueError as exc:
                    raise TwitterAPIResponseError("X API returned invalid JSON") from exc
                if not isinstance(decoded, dict):
                    raise TwitterAPIResponseError("X API returned a non-object JSON response")
                return cast(dict[str, Any], decoded), rate_limit

            if response.status_code in {401, 403}:
                raise TwitterAPIAuthError(
                    "RapidAPI authentication failed; check RAPIDAPI_KEY and subscription status"
                )

            if response.status_code == 429:
                last_error = TwitterAPIRateLimitError("X API rate limit exceeded")
                if attempt >= self._settings.max_retries:
                    raise last_error
                await asyncio.sleep(self._retry_after_seconds(response.headers, attempt))
                continue

            if response.status_code >= 500:
                last_error = TwitterAPIResponseError(
                    f"X API server error: HTTP {response.status_code}"
                )
                if attempt >= self._settings.max_retries:
                    raise last_error
                await asyncio.sleep(self._backoff_delay(attempt))
                continue

            detail = response.text.strip().replace("\n", " ")[:200]
            suffix = f": {detail}" if detail else ""
            raise TwitterAPIResponseError(f"X API returned HTTP {response.status_code}{suffix}")

        raise last_error or TwitterAPIError("X API request failed")

    def _backoff_delay(self, attempt: int) -> float:
        base = self._settings.retry_backoff_seconds * (2**attempt)
        jitter = random.uniform(0, min(0.25, base)) if base else 0.0
        return float(min(base + jitter, self._settings.max_retry_wait_seconds))

    def _retry_after_seconds(self, headers: httpx.Headers, attempt: int) -> float:
        retry_after = headers.get("retry-after")
        if retry_after:
            try:
                return min(float(retry_after), self._settings.max_retry_wait_seconds)
            except ValueError:
                try:
                    parsed = parsedate_to_datetime(retry_after)
                    seconds = max(0.0, parsed.timestamp() - time.time())
                    return min(seconds, self._settings.max_retry_wait_seconds)
                except (TypeError, ValueError):
                    pass

        reset = headers.get("x-ratelimit-reset")
        if reset:
            try:
                reset_value = float(reset)
                seconds = reset_value - time.time() if reset_value > time.time() else reset_value
                return min(max(0.0, seconds), self._settings.max_retry_wait_seconds)
            except ValueError:
                pass
        return self._backoff_delay(attempt)

    @staticmethod
    def _rate_limit_from_headers(headers: httpx.Headers) -> RateLimitSnapshot:
        reset_value = headers.get("x-ratelimit-reset")
        try:
            reset = float(reset_value) if reset_value is not None else None
        except ValueError:
            reset = None
        return RateLimitSnapshot(
            limit=_optional_int(headers.get("x-ratelimit-limit")),
            remaining=_optional_int(headers.get("x-ratelimit-remaining")),
            reset=reset,
            quota_limit=_optional_int(headers.get("x-ratelimit-requests-limit")),
            quota_remaining=_optional_int(headers.get("x-ratelimit-requests-remaining")),
        )

    def _normalize_page(
        self,
        payload: dict[str, Any],
        *,
        source_type: SourceType,
        source_key: str,
        rate_limit: RateLimitSnapshot,
    ) -> TweetPage:
        status = str(payload.get("status", "")).lower()
        if status in {"error", "failed", "failure"}:
            detail_value = payload.get("message") or payload.get("error") or status
            detail = str(detail_value).strip().replace("\n", " ")[:200]
            raise TwitterAPIResponseError(f"X API reported failure: {detail}")

        raw_timeline = payload.get("timeline")
        if raw_timeline is None:
            raw_timeline = payload.get("tweets", payload.get("results", []))
        if not isinstance(raw_timeline, list):
            raise TwitterAPIResponseError("X API response does not contain a timeline list")

        tweets: list[Tweet] = []
        for raw_item in raw_timeline:
            if not isinstance(raw_item, Mapping):
                continue
            tweet = self._normalize_tweet(raw_item, source_type=source_type, source_key=source_key)
            if tweet is not None:
                tweets.append(tweet)

        cursor = payload.get("next_cursor") or payload.get("next_cursor_str")
        return TweetPage(
            tweets=tweets,
            next_cursor=str(cursor) if cursor else None,
            rate_limit=rate_limit,
            raw_payload=payload,
        )

    @staticmethod
    def _normalize_tweet(
        item: Mapping[str, Any],
        *,
        source_type: SourceType,
        source_key: str,
    ) -> Tweet | None:
        tweet_id_value = (
            item.get("tweet_id") or item.get("rest_id") or item.get("id_str") or item.get("id")
        )
        text_value = item.get("text") or item.get("full_text")
        if tweet_id_value is None or text_value is None:
            return None

        tweet_id = str(tweet_id_value)
        text = str(text_value)
        author_value = item.get("author") or item.get("user_info") or item.get("user") or {}
        author = author_value if isinstance(author_value, Mapping) else {}
        handle_value = (
            item.get("screen_name")
            or author.get("screen_name")
            or author.get("userName")
            or author.get("username")
        )
        author_handle = str(handle_value).lstrip("@") if handle_value else None
        name_value = author.get("name") or item.get("name")
        author_name = str(name_value) if name_value else None
        followers_value = author.get("followers_count")
        author_followers = _as_int(followers_value) if followers_value is not None else None
        verified_value = author.get("verified")
        author_verified = bool(verified_value) if verified_value is not None else None

        tweet_type_value = item.get("type")
        tweet_type = str(tweet_type_value) if tweet_type_value else None
        is_promoted = tweet_id.startswith("promoted-") or (tweet_type or "").lower() in {
            "ad",
            "advertisement",
            "promoted",
        }
        tweet_url = None
        if author_handle and _NUMERIC_TWEET_ID.fullmatch(tweet_id):
            tweet_url = f"https://x.com/{author_handle}/status/{tweet_id}"

        metrics = TweetMetrics(
            likes=_as_int(item.get("favorites", item.get("favorite_count", item.get("likes")))),
            retweets=_as_int(item.get("retweets", item.get("retweet_count"))),
            replies=_as_int(item.get("replies", item.get("reply_count"))),
            quotes=_as_int(item.get("quotes", item.get("quote_count"))),
            bookmarks=_as_int(item.get("bookmarks", item.get("bookmark_count"))),
            views=_as_int(item.get("views", item.get("view_count"))),
        )

        conversation_value = item.get("conversation_id") or item.get("conversation_id_str")
        reply_tweet_value = item.get("in_reply_to_status_id_str") or item.get(
            "in_reply_to_status_id"
        )
        reply_handle_value = item.get("in_reply_to_screen_name")

        return Tweet(
            tweet_id=tweet_id,
            author_handle=author_handle,
            author_name=author_name,
            author_followers=author_followers,
            author_verified=author_verified,
            created_at=_parse_datetime(item.get("created_at")),
            text=text,
            language=str(item["lang"]) if item.get("lang") else None,
            metrics=metrics,
            tweet_url=tweet_url,
            external_links=_collect_entity_links(item, text),
            media_urls=_collect_media_urls(item.get("media", {})),
            tweet_type=tweet_type,
            is_promoted=is_promoted,
            conversation_id=str(conversation_value) if conversation_value else None,
            in_reply_to_tweet_id=str(reply_tweet_value) if reply_tweet_value else None,
            in_reply_to_handle=str(reply_handle_value) if reply_handle_value else None,
            is_reply=bool(reply_tweet_value or reply_handle_value),
            source_type=source_type,
            source_key=source_key,
            raw=dict(item),
        )

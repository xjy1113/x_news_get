from datetime import UTC, datetime

import httpx
import pytest
import respx

from x_news_get.clients.twitter_api45 import TwitterAPI45Client
from x_news_get.collectors.x_api import XAPICollector
from x_news_get.exceptions import TwitterAPIResponseError
from x_news_get.settings import Settings

BASE_URL = "https://twitter-api45.p.rapidapi.com"


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "rapidapi_key": "test-key",
        "twitter_api_base_url": BASE_URL,
        "max_retries": 0,
        "retry_backoff_seconds": 0,
        "max_retry_wait_seconds": 0,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def test_settings_normalizes_endpoint_url_to_api_origin() -> None:
    settings = make_settings(
        twitter_api_base_url=(f"{BASE_URL}/community_info.php?community_id=1493290339532222469")
    )
    assert settings.twitter_api_base_url == BASE_URL


@pytest.mark.asyncio
@respx.mock
async def test_search_normalizes_tweet_and_rate_limit() -> None:
    route = respx.get(f"{BASE_URL}/search.php").mock(
        return_value=httpx.Response(
            200,
            headers={
                "x-ratelimit-limit": "60",
                "x-ratelimit-remaining": "59",
                "x-ratelimit-requests-limit": "1000",
                "x-ratelimit-requests-remaining": "999",
            },
            json={
                "timeline": [
                    {
                        "type": "tweet",
                        "tweet_id": "1900000000000000001",
                        "screen_name": "OpenAI",
                        "created_at": "Tue Aug 12 10:00:00 +0000 2026",
                        "text": "A new model is available https://t.co/demo",
                        "lang": "en",
                        "favorites": "1,200",
                        "retweets": 300,
                        "replies": 40,
                        "quotes": 20,
                        "bookmarks": 90,
                        "views": "10,000",
                        "conversation_id": "1900000000000000001",
                        "user_info": {
                            "name": "OpenAI",
                            "screen_name": "OpenAI",
                            "followers_count": 9000000,
                            "verified": True,
                        },
                        "entities": {
                            "urls": [
                                {
                                    "url": "https://t.co/demo",
                                    "expanded_url": "https://openai.com/news/demo",
                                }
                            ]
                        },
                        "media": {
                            "photo": [{"media_url_https": "https://pbs.twimg.com/media/demo.jpg"}]
                        },
                    }
                ],
                "next_cursor": "cursor-2",
            },
        )
    )

    async with httpx.AsyncClient() as http_client:
        client = TwitterAPI45Client(make_settings(), http_client=http_client)
        page = await client.search("LLM", search_type="Latest")

    assert route.called
    request = route.calls.last.request
    assert request.url.params["query"] == "LLM"
    assert request.url.params["search_type"] == "Latest"
    assert request.headers["x-rapidapi-key"] == "test-key"
    assert page.next_cursor == "cursor-2"
    assert page.rate_limit.remaining == 59
    assert page.rate_limit.quota_remaining == 999

    tweet = page.tweets[0]
    assert tweet.author_handle == "OpenAI"
    assert tweet.tweet_url == "https://x.com/OpenAI/status/1900000000000000001"
    assert tweet.metrics.likes == 1200
    assert tweet.metrics.retweets == 300
    assert tweet.metrics.views == 10000
    assert tweet.author_followers == 9000000
    assert tweet.author_verified is True
    assert tweet.conversation_id == "1900000000000000001"
    assert tweet.is_reply is False
    assert tweet.external_links == [
        "https://openai.com/news/demo",
        "https://t.co/demo",
    ]
    assert tweet.media_urls == ["https://pbs.twimg.com/media/demo.jpg"]


@pytest.mark.asyncio
@respx.mock
async def test_timeline_supports_nested_author_shape() -> None:
    respx.get(f"{BASE_URL}/timeline.php").mock(
        return_value=httpx.Response(
            200,
            json={
                "timeline": [
                    {
                        "tweet_id": "1900000000000000002",
                        "created_at": "Tue Aug 12 09:00:00 +0000 2026",
                        "text": "Research update",
                        "author": {"name": "AI Lab", "screen_name": "AILab"},
                        "favorite_count": 25,
                        "retweet_count": 5,
                        "in_reply_to_status_id_str": "1900000000000000000",
                        "in_reply_to_screen_name": "Researcher",
                    }
                ]
            },
        )
    )

    async with httpx.AsyncClient() as http_client:
        client = TwitterAPI45Client(make_settings(), http_client=http_client)
        page = await client.timeline("@AILab")

    tweet = page.tweets[0]
    assert tweet.author_name == "AI Lab"
    assert tweet.author_handle == "AILab"
    assert tweet.metrics.likes == 25
    assert tweet.source_type == "timeline"
    assert tweet.source_key == "AILab"
    assert tweet.is_reply is True
    assert tweet.in_reply_to_tweet_id == "1900000000000000000"
    assert tweet.in_reply_to_handle == "Researcher"


@pytest.mark.asyncio
@respx.mock
async def test_rate_limit_response_is_retried() -> None:
    route = respx.get(f"{BASE_URL}/search.php").mock(
        side_effect=[
            httpx.Response(429, headers={"x-ratelimit-reset": "0"}),
            httpx.Response(200, json={"timeline": []}),
        ]
    )

    async with httpx.AsyncClient() as http_client:
        client = TwitterAPI45Client(
            make_settings(max_retries=1),
            http_client=http_client,
        )
        page = await client.search("Gemini")

    assert route.call_count == 2
    assert page.tweets == []


@pytest.mark.asyncio
@respx.mock
async def test_provider_failure_payload_is_not_reported_as_empty_result() -> None:
    respx.get(f"{BASE_URL}/search.php").mock(
        return_value=httpx.Response(200, json={"status": "failed", "message": "bad query"})
    )

    async with httpx.AsyncClient() as http_client:
        client = TwitterAPI45Client(make_settings(), http_client=http_client)
        with pytest.raises(TwitterAPIResponseError, match="bad query"):
            await client.search("LLM")


@pytest.mark.asyncio
@respx.mock
async def test_collector_paginates_deduplicates_and_filters_by_time() -> None:
    route = respx.get(f"{BASE_URL}/search.php").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "timeline": [
                        {
                            "tweet_id": "1900000000000000003",
                            "screen_name": "AIResearcher",
                            "created_at": "Tue Aug 12 11:00:00 +0000 2026",
                            "text": "Fresh AI research",
                        },
                        {
                            "tweet_id": "1900000000000000003",
                            "screen_name": "AIResearcher",
                            "created_at": "Tue Aug 12 11:00:00 +0000 2026",
                            "text": "Fresh AI research",
                        },
                    ],
                    "next_cursor": "next-page",
                },
            ),
            httpx.Response(
                200,
                json={
                    "timeline": [
                        {
                            "tweet_id": "1900000000000000004",
                            "screen_name": "OldAccount",
                            "created_at": "Sun Aug 09 11:00:00 +0000 2026",
                            "text": "Old AI message",
                        }
                    ],
                    "next_cursor": "unused",
                },
            ),
        ]
    )

    async with httpx.AsyncClient() as http_client:
        client = TwitterAPI45Client(make_settings(), http_client=http_client)
        collector = XAPICollector(client)
        result = await collector.collect_search(
            "AI",
            lookback_hours=24,
            max_pages=5,
            now=datetime(2026, 8, 12, 12, 0, tzinfo=UTC),
        )

    assert route.call_count == 2
    assert result.pages_fetched == 2
    assert result.candidates_received == 3
    assert result.discarded_before_since == 1
    assert [tweet.tweet_id for tweet in result.tweets] == ["1900000000000000003"]
    assert route.calls[1].request.url.params["cursor"] == "next-page"

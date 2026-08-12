from datetime import UTC, datetime

import httpx
import pytest
import respx

from x_news_get.ai.openai_compatible import OpenAICompatibleTweetProcessor
from x_news_get.models import Tweet


@pytest.mark.asyncio
@respx.mock
async def test_agent_plan_url_is_normalized_and_structured_result_is_parsed() -> None:
    route = respx.post("https://ark.cn-beijing.volces.com/api/plan/v3/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": """{
                              "items": [{
                                "tweet_id": "tweet-1",
                                "summary_cn": "发布了一个新的AI模型。",
                                "category": "new_model",
                                "relevance_score": 95,
                                "quality_score": 90,
                                "is_ai_news": true,
                                "semantic_key": "lab-launch-model-v1",
                                "reject_reason": null
                              }]
                            }"""
                        }
                    }
                ]
            },
        )
    )
    async with httpx.AsyncClient() as http_client:
        processor = OpenAICompatibleTweetProcessor(
            base_url="https://ark.cn-beijing.volces.com/api/plan",
            api_key="test-key",
            model="glm-5.2",
            http_client=http_client,
        )
        outcome = await processor.enrich(
            [
                Tweet(
                    tweet_id="tweet-1",
                    created_at=datetime(2026, 8, 12, 12, 0, tzinfo=UTC),
                    text="We launched a new AI model.",
                    source_type="search",
                    source_key="AI",
                )
            ]
        )

    assert route.called
    assert route.calls.last.request.headers["authorization"] == "Bearer test-key"
    assert outcome.failed_tweet_ids == []
    assert outcome.items[0].semantic_key == "lab-launch-model-v1"


@pytest.mark.asyncio
@respx.mock
async def test_invalid_batch_is_split_and_retried() -> None:
    def valid_response(tweet_id: str) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"items":[{"tweet_id":"'
                                + tweet_id
                                + '","summary_cn":"AI新闻","category":"industry",'
                                '"relevance_score":80,"quality_score":70,'
                                '"is_ai_news":true,"semantic_key":"ai-news",'
                                '"reject_reason":null}]}'
                            )
                        }
                    }
                ]
            },
        )

    route = respx.post("https://example.com/v1/chat/completions").mock(
        side_effect=[
            httpx.Response(200, json={"choices": [{"message": {"content": "{bad"}}]}),
            valid_response("tweet-1"),
            valid_response("tweet-2"),
        ]
    )
    tweets = [
        Tweet(
            tweet_id=f"tweet-{index}",
            text="AI news",
            source_type="search",
            source_key="AI",
        )
        for index in (1, 2)
    ]
    async with httpx.AsyncClient() as http_client:
        processor = OpenAICompatibleTweetProcessor(
            base_url="https://example.com/v1",
            api_key="test-key",
            model="test-model",
            batch_size=2,
            http_client=http_client,
        )
        outcome = await processor.enrich(tweets)

    assert route.call_count == 3
    assert outcome.failed_tweet_ids == []
    assert {item.tweet_id for item in outcome.items} == {"tweet-1", "tweet-2"}

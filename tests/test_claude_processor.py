from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from claude_agent_sdk import ClaudeAgentOptions, ResultMessage

from x_news_get.ai.claude_processor import ClaudeTweetProcessor
from x_news_get.models import Tweet


@pytest.mark.asyncio
async def test_claude_processor_uses_no_tools_and_parses_structured_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_options: list[ClaudeAgentOptions] = []

    async def fake_query(
        *,
        prompt: str,
        options: ClaudeAgentOptions,
    ) -> AsyncIterator[ResultMessage]:
        assert "tweet-1" in prompt
        observed_options.append(options)
        yield ResultMessage(
            subtype="success",
            duration_ms=10,
            duration_api_ms=5,
            is_error=False,
            num_turns=1,
            session_id="test",
            total_cost_usd=0.01,
            structured_output={
                "items": [
                    {
                        "tweet_id": "tweet-1",
                        "summary_cn": "某实验室发布了新的大模型。",
                        "category": "new_model",
                        "relevance_score": 98,
                        "quality_score": 95,
                        "is_ai_news": True,
                        "semantic_key": "lab-new-model-2026",
                        "reject_reason": None,
                    }
                ]
            },
        )

    monkeypatch.setattr("x_news_get.ai.claude_processor.query", fake_query)
    processor = ClaudeTweetProcessor(
        model="claude-test",
        batch_size=10,
        max_budget_usd_per_batch=0.10,
    )
    outcome = await processor.enrich(
        [
            Tweet(
                tweet_id="tweet-1",
                author_handle="AILab",
                created_at=datetime(2026, 8, 12, 12, 0, tzinfo=UTC),
                text="We released a new model.",
                source_type="search",
                source_key="AI",
            )
        ]
    )

    assert outcome.failed_tweet_ids == []
    assert outcome.total_cost_usd == 0.01
    assert outcome.items[0].category == "new_model"
    assert observed_options[0].tools == []
    assert observed_options[0].allowed_tools == []
    assert observed_options[0].setting_sources == []

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from claude_agent_sdk import ClaudeAgentOptions, ResultMessage
from pydantic import SecretStr

from x_news_get.assistant import ClaudeChatService
from x_news_get.settings import Settings
from x_news_get.storage.database import Database


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        RAPIDAPI_KEY=SecretStr("test-key"),
        database_url=f"sqlite:///{tmp_path / 'assistant.db'}",
        llm_enabled=True,
        llm_base_url="https://example.com/api/plan",
        llm_api_key=SecretStr("llm-key"),
        llm_model="test-model",
    )


@pytest.mark.asyncio
async def test_chat_persists_session_and_injects_explicit_memory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    database = Database(settings.database_url)
    database.create_schema()
    service = ClaudeChatService(settings, database)
    service.remember(123, "称呼", "小宇")
    observed: list[ClaudeAgentOptions] = []

    async def fake_query(
        *,
        prompt: str,
        options: ClaudeAgentOptions,
    ) -> AsyncIterator[ResultMessage]:
        observed.append(options)
        yield ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=1,
            is_error=False,
            num_turns=1,
            session_id="session-1",
            result=f"reply:{prompt}",
        )

    monkeypatch.setattr("x_news_get.assistant.query", fake_query)

    assert await service.ask(123, "你好") == "reply:你好"
    service.clear_runtime_sessions()
    assert await service.ask(123, "继续") == "reply:继续"

    assert observed[0].resume is None
    assert observed[1].resume == "session-1"
    assert observed[0].tools == []
    assert observed[0].allowed_tools == []
    assert isinstance(observed[0].system_prompt, str)
    assert '"称呼": "小宇"' in observed[0].system_prompt
    assert observed[0].env["ANTHROPIC_AUTH_TOKEN"] == "llm-key"
    assert observed[0].env["ANTHROPIC_API_KEY"] == ""

    await service.reset(123)
    assert database.get_assistant_session(123) is None


def test_memory_and_daily_preferences_are_persisted(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    database = Database(settings.database_url)
    database.create_schema()
    service = ClaudeChatService(settings, database)

    service.remember(123, "语言", "默认使用中文")
    assert database.assistant_memories(123)[0].memory_value == "默认使用中文"
    assert service.forget(123, "语言")
    assert database.assistant_memories(123) == []

    preferences = database.update_daily_report_preferences(
        123,
        default_enabled=True,
        default_time="09:00",
        default_timezone="Asia/Shanghai",
        default_limit=30,
        enabled=False,
        daily_time="08:30",
        report_limit=40,
    )
    assert not preferences.daily_enabled
    assert preferences.daily_time == "08:30"
    assert preferences.report_limit == 40

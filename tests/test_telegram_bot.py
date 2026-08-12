from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import SecretStr

from x_news_get.settings import Settings
from x_news_get.telegram_bot import TelegramAINewsBot, seconds_until_next_run


def test_seconds_until_next_run_uses_configured_timezone() -> None:
    timezone = ZoneInfo("Asia/Shanghai")
    before = datetime(2026, 8, 12, 8, 30, tzinfo=timezone)
    after = datetime(2026, 8, 12, 9, 30, tzinfo=timezone)

    assert (
        seconds_until_next_run(
            daily_time="09:00",
            timezone_name="Asia/Shanghai",
            now=before,
        )
        == 30 * 60
    )
    assert (
        seconds_until_next_run(
            daily_time="09:00",
            timezone_name="Asia/Shanghai",
            now=after,
        )
        == 23.5 * 60 * 60
    )


def test_bot_builds_all_command_handlers_without_network(tmp_path: Path) -> None:
    settings = Settings(
        RAPIDAPI_KEY=SecretStr("test-key"),
        database_url=f"sqlite:///{tmp_path / 'telegram.db'}",
        telegram_bot_token=SecretStr("123456:test-token"),
        telegram_user_id=123,
        llm_enabled=True,
        llm_base_url="https://example.com/api/plan",
        llm_api_key=SecretStr("llm-key"),
        llm_model="test-model",
    )
    bot = TelegramAINewsBot(settings)
    application = bot.build_application()

    assert application.handlers
    assert settings.has_telegram_configuration

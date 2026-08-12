from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
    )

    rapidapi_key: SecretStr = Field(alias="RAPIDAPI_KEY")
    rapidapi_host: str = Field(
        default="twitter-api45.p.rapidapi.com",
        alias="RAPIDAPI_HOST",
    )
    twitter_api_base_url: str = Field(
        default="https://twitter-api45.p.rapidapi.com",
        alias="TWITTER_API_BASE_URL",
    )

    app_timezone: str = Field(default="Asia/Shanghai", alias="APP_TIMEZONE")
    default_lookback_hours: int = Field(default=24, ge=1, le=24 * 30)
    max_concurrency: int = Field(default=4, ge=1, le=20)
    max_pages_per_account: int = Field(default=1, ge=1, le=100)
    max_pages_per_query: int = Field(default=2, ge=1, le=100)
    request_timeout_seconds: float = Field(default=20.0, gt=0, le=180)
    max_retries: int = Field(default=3, ge=0, le=10)
    retry_backoff_seconds: float = Field(default=0.8, ge=0, le=30)
    max_retry_wait_seconds: float = Field(default=60.0, ge=0, le=900)

    database_url: str = Field(default="sqlite:///data/x_ai_news.db")
    scanner_config_path: Path = Field(default=Path("config/scanner.yaml"))
    raw_output_dir: Path = Field(default=Path("data/raw"))
    report_output_dir: Path = Field(default=Path("reports"))

    telegram_bot_token: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("TELEGRAM_BOT_TOKEN", "BOT_TOKEN"),
    )
    telegram_user_id: int | None = Field(
        default=None,
        validation_alias=AliasChoices("TELEGRAM_USER_ID", "USER_ID"),
    )
    telegram_chat_id: int | None = Field(default=None, alias="TELEGRAM_CHAT_ID")
    telegram_daily_enabled: bool = Field(default=True, alias="TELEGRAM_DAILY_ENABLED")
    telegram_daily_time: str = Field(default="09:00", alias="TELEGRAM_DAILY_TIME")
    telegram_report_limit: int = Field(
        default=30,
        ge=1,
        le=100,
        alias="TELEGRAM_REPORT_LIMIT",
    )
    telegram_chat_model: str | None = Field(default=None, alias="TELEGRAM_CHAT_MODEL")

    claude_enabled: bool = Field(default=False)
    claude_model: str = Field(default="claude-sonnet-5")
    claude_batch_size: int = Field(default=10, ge=1, le=50)
    claude_max_budget_usd_per_batch: float = Field(default=0.10, gt=0, le=10)

    llm_enabled: bool = Field(default=False)
    llm_base_url: str | None = Field(default=None)
    llm_api_key: SecretStr | None = Field(default=None)
    llm_model: str | None = Field(default=None)
    llm_batch_size: int = Field(default=10, ge=1, le=50)
    llm_timeout_seconds: float = Field(default=120.0, gt=0, le=600)
    llm_max_retries: int = Field(default=2, ge=0, le=10)

    @property
    def has_llm_configuration(self) -> bool:
        return bool(
            self.llm_base_url
            and self.llm_model
            and self.llm_api_key
            and self.llm_api_key.get_secret_value().strip()
        )

    @property
    def ai_enabled(self) -> bool:
        return (self.llm_enabled and self.has_llm_configuration) or self.claude_enabled

    @property
    def has_telegram_configuration(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_bot_token.get_secret_value().strip())

    @property
    def assistant_model(self) -> str:
        return self.telegram_chat_model or self.llm_model or self.claude_model

    @field_validator("rapidapi_key")
    @classmethod
    def validate_rapidapi_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("RAPIDAPI_KEY is empty")
        return value

    @field_validator("twitter_api_base_url")
    @classmethod
    def normalize_base_url(cls, value: str) -> str:
        parsed = urlsplit(value.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("TWITTER_API_BASE_URL must be an absolute HTTP(S) URL")
        return urlunsplit((parsed.scheme, parsed.netloc, "", "", "")).rstrip("/")

    @field_validator("app_timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown timezone: {value}") from exc
        return value

    @field_validator("telegram_daily_time")
    @classmethod
    def validate_telegram_daily_time(cls, value: str) -> str:
        parts = value.strip().split(":")
        if len(parts) != 2 or not all(part.isdigit() for part in parts):
            raise ValueError("TELEGRAM_DAILY_TIME must use HH:MM")
        hour, minute = (int(part) for part in parts)
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError("TELEGRAM_DAILY_TIME must be between 00:00 and 23:59")
        return f"{hour:02d}:{minute:02d}"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]

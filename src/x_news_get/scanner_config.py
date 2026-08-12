from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator


class ScanDefinition(BaseModel):
    """Sources and operational limits for one recurring scan."""

    accounts: list[str]
    keywords: list[str]
    interval_minutes: int = Field(default=30, ge=1, le=24 * 60)
    lookback_hours: int = Field(default=24, ge=1, le=24 * 30)
    account_pages: int = Field(default=1, ge=1, le=100)
    keyword_pages: int = Field(default=2, ge=1, le=100)
    keyword_top_n: int = Field(default=30, ge=1, le=500)
    max_concurrency: int = Field(default=4, ge=1, le=20)
    minimum_quota_remaining: int = Field(default=50, ge=0)
    min_ai_relevance_score: int = Field(default=60, ge=0, le=100)
    min_ai_quality_score: int = Field(default=55, ge=0, le=100)
    event_window_days: int = Field(default=7, ge=1, le=90)
    semantic_similarity_threshold: float = Field(default=92.0, ge=0, le=100)
    content_similarity_threshold: float = Field(default=97.0, ge=0, le=100)

    @field_validator("accounts")
    @classmethod
    def normalize_accounts(cls, values: list[str]) -> list[str]:
        normalized = [value.strip().lstrip("@") for value in values if value.strip()]
        if not normalized:
            raise ValueError("at least one account is required")
        return list(dict.fromkeys(normalized))

    @field_validator("keywords")
    @classmethod
    def normalize_keywords(cls, values: list[str]) -> list[str]:
        normalized = [value.strip() for value in values if value.strip()]
        if not normalized:
            raise ValueError("at least one keyword is required")
        return list(dict.fromkeys(normalized))


def load_scan_definition(path: Path) -> ScanDefinition:
    if not path.exists():
        raise FileNotFoundError(f"scanner config not found: {path}")
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"scanner config must contain a YAML object: {path}")
    return ScanDefinition.model_validate(payload)

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from x_news_get.models import FetchResult, Tweet
from x_news_get.storage.json_store import default_output_path, save_fetch_result


def test_fetch_result_is_saved_atomically(tmp_path: Path) -> None:
    now = datetime(2026, 8, 12, 12, 0, tzinfo=UTC)
    result = FetchResult(
        source_type="search",
        source_key="AI / LLM",
        collected_at=now,
        since=now - timedelta(hours=24),
        pages_fetched=1,
        candidates_received=1,
        discarded_before_since=0,
        unparseable_dates=0,
        tweets=[
            Tweet(
                tweet_id="1900000000000000005",
                author_handle="OpenAI",
                created_at=now,
                text="Example",
                source_type="search",
                source_key="AI / LLM",
            )
        ],
    )
    target = default_output_path(result, tmp_path)
    saved_path = save_fetch_result(result, target)

    assert saved_path.exists()
    assert saved_path.name == "search_AI_LLM_20260812T120000Z.json"
    payload = json.loads(saved_path.read_text(encoding="utf-8"))
    assert payload["tweets"][0]["tweet_id"] == "1900000000000000005"
    assert not target.with_suffix(".json.tmp").exists()

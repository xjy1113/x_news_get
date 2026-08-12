import re
from pathlib import Path

from x_news_get.models import FetchResult


def _safe_filename_part(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())
    return normalized.strip("._")[:60] or "query"


def default_output_path(result: FetchResult, output_dir: Path) -> Path:
    timestamp = result.collected_at.strftime("%Y%m%dT%H%M%SZ")
    key = _safe_filename_part(result.source_key)
    return output_dir / f"{result.source_type}_{key}_{timestamp}.json"


def save_fetch_result(result: FetchResult, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(f"{path.suffix}.tmp")
    temporary_path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
    temporary_path.replace(path)
    return path.resolve()

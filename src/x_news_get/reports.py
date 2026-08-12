from __future__ import annotations

import html
import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from x_news_get.storage.database import Database, NewsEventRow, TweetObservationRow

ReportFormat = Literal["markdown", "json", "html"]

_CATEGORY_LABELS = {
    "new_model": "新模型发布",
    "research": "论文与研究",
    "product": "产品更新",
    "industry": "行业动态",
    "policy": "政策监管",
    "opinion": "观点评论",
    "other": "其他",
}
_CATEGORY_ORDER = {name: index for index, name in enumerate(_CATEGORY_LABELS)}


class DailyReportItem(BaseModel):
    event_id: int
    category: str
    title: str
    summary: str
    publisher_handle: str | None = None
    publisher_name: str | None = None
    published_at: datetime
    tweet_url: str | None = None
    related_links: list[str] = Field(default_factory=list)
    likes: int = 0
    retweets: int = 0
    replies: int = 0
    views: int = 0
    relevance_score: int = 0
    quality_score: int = 0
    engagement_score: float = 0.0
    source_keys: list[str] = Field(default_factory=list)
    observations_in_window: int = 1


class DailyReport(BaseModel):
    generated_at: datetime
    window_start: datetime
    window_end: datetime
    timezone_name: str
    hours: int
    item_count: int
    items: list[DailyReportItem]


class GeneratedReport(BaseModel):
    report: DailyReport
    files: dict[ReportFormat, Path]


def build_daily_report(
    database: Database,
    *,
    hours: int = 24,
    limit: int = 30,
    timezone_name: str = "Asia/Shanghai",
    now: datetime | None = None,
) -> DailyReport:
    """Build a deduplicated event report from tweets published in a rolling window."""
    if hours < 1:
        raise ValueError("hours must be at least 1")
    if limit < 1:
        raise ValueError("limit must be at least 1")
    generated_at = now or datetime.now(UTC)
    if generated_at.tzinfo is None:
        generated_at = generated_at.replace(tzinfo=UTC)
    generated_at = generated_at.astimezone(UTC)
    window_start = generated_at - timedelta(hours=hours)

    database.create_schema()
    with Session(database.engine) as session:
        pairs = list(
            session.execute(
                select(TweetObservationRow, NewsEventRow)
                .join(NewsEventRow, TweetObservationRow.event_id == NewsEventRow.id)
                .where(
                    TweetObservationRow.published_at.is_not(None),
                    TweetObservationRow.published_at >= window_start,
                    TweetObservationRow.published_at <= generated_at,
                    TweetObservationRow.processing_status.in_({"kept", "duplicate"}),
                    TweetObservationRow.ai_status == "complete",
                    NewsEventRow.status == "active",
                )
            )
        )

    grouped: dict[int, list[tuple[TweetObservationRow, NewsEventRow]]] = defaultdict(list)
    for observation, event in pairs:
        grouped[event.id].append((observation, event))

    items: list[DailyReportItem] = []
    for event_pairs in grouped.values():
        representative, event = max(event_pairs, key=lambda pair: _representative_score(pair[0]))
        assert representative.published_at is not None
        source_keys = sorted(
            {source for observation, _ in event_pairs for source in observation.source_keys}
        )
        items.append(
            DailyReportItem(
                event_id=event.id,
                category=event.category,
                title=representative.content_summary,
                summary=representative.content_summary,
                publisher_handle=representative.publisher_handle,
                publisher_name=representative.publisher_name,
                published_at=_ensure_utc(representative.published_at),
                tweet_url=representative.tweet_url,
                related_links=representative.related_links,
                likes=representative.likes,
                retweets=representative.retweets,
                replies=representative.replies,
                views=representative.views,
                relevance_score=representative.ai_relevance_score or 0,
                quality_score=representative.ai_quality_score or 0,
                engagement_score=representative.engagement_score,
                source_keys=source_keys,
                observations_in_window=len(event_pairs),
            )
        )

    items.sort(
        key=lambda item: (
            item.quality_score,
            item.relevance_score,
            item.engagement_score,
            item.published_at.timestamp(),
        ),
        reverse=True,
    )
    items = items[:limit]
    return DailyReport(
        generated_at=generated_at,
        window_start=window_start,
        window_end=generated_at,
        timezone_name=timezone_name,
        hours=hours,
        item_count=len(items),
        items=items,
    )


def generate_daily_report(
    database: Database,
    *,
    output_dir: Path,
    formats: set[ReportFormat] | None = None,
    hours: int = 24,
    limit: int = 30,
    timezone_name: str = "Asia/Shanghai",
    now: datetime | None = None,
) -> GeneratedReport:
    selected_formats = formats or {"markdown", "json", "html"}
    report = build_daily_report(
        database,
        hours=hours,
        limit=limit,
        timezone_name=timezone_name,
        now=now,
    )
    local_generated = report.generated_at.astimezone(ZoneInfo(timezone_name))
    stem = local_generated.strftime("ai-news-%Y%m%d-%H%M")
    output_dir.mkdir(parents=True, exist_ok=True)
    files: dict[ReportFormat, Path] = {}
    renderers = {
        "markdown": (".md", render_markdown),
        "json": (".json", render_json),
        "html": (".html", render_html),
    }
    for format_name in sorted(selected_formats):
        suffix, renderer = renderers[format_name]
        target = output_dir / f"{stem}{suffix}"
        _write_text_atomically(target, renderer(report))
        files[format_name] = target
    return GeneratedReport(report=report, files=files)


def render_markdown(report: DailyReport) -> str:
    timezone = ZoneInfo(report.timezone_name)
    start = report.window_start.astimezone(timezone).strftime("%Y-%m-%d %H:%M")
    end = report.window_end.astimezone(timezone).strftime("%Y-%m-%d %H:%M")
    lines = [
        "# AI 新闻日报",
        "",
        f"> 统计区间：{start} 至 {end}（{report.timezone_name}，滚动{report.hours}小时）",
        f"> 去重后事件：{report.item_count} 条",
    ]
    if not report.items:
        lines.extend(["", "近24小时没有通过质量筛选的 AI 新闻事件。", ""])
        return "\n".join(lines)

    grouped: dict[str, list[DailyReportItem]] = defaultdict(list)
    for item in report.items:
        grouped[item.category].append(item)
    index = 1
    for category in sorted(grouped, key=lambda value: _CATEGORY_ORDER.get(value, 99)):
        lines.extend(["", f"## {_CATEGORY_LABELS.get(category, category)}", ""])
        for item in grouped[category]:
            publisher = _publisher_label(item)
            local_time = item.published_at.astimezone(timezone).strftime("%m-%d %H:%M")
            lines.append(f"### {index}. {item.title}")
            lines.append("")
            lines.append(
                f"- 来源：{publisher} · {local_time} · "
                f"质量 {item.quality_score} / 相关度 {item.relevance_score}"
            )
            lines.append(
                f"- 互动：👍 {item.likes} · 🔁 {item.retweets} · 💬 {item.replies} · 👁 {item.views}"
            )
            links = _item_links(item)
            if links:
                lines.append(f"- 链接：{' · '.join(links)}")
            lines.append("")
            index += 1
    return "\n".join(lines).rstrip() + "\n"


def render_json(report: DailyReport) -> str:
    return json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"


def render_html(report: DailyReport) -> str:
    timezone = ZoneInfo(report.timezone_name)
    start = report.window_start.astimezone(timezone).strftime("%Y-%m-%d %H:%M")
    end = report.window_end.astimezone(timezone).strftime("%Y-%m-%d %H:%M")
    cards: list[str] = []
    for item in report.items:
        publisher = html.escape(_publisher_label(item))
        local_time = item.published_at.astimezone(timezone).strftime("%m-%d %H:%M")
        links = " ".join(
            f'<a href="{html.escape(url, quote=True)}">{html.escape(label)}</a>'
            for label, url in _raw_item_links(item)
        )
        cards.append(
            "<article>"
            "<span class=category>"
            f"{html.escape(_CATEGORY_LABELS.get(item.category, item.category))}"
            "</span>"
            f"<h2>{html.escape(item.title)}</h2>"
            f"<p class=meta>{publisher} · {local_time} · 质量 {item.quality_score} · "
            f"相关度 {item.relevance_score}</p>"
            f"<p>👍 {item.likes}　🔁 {item.retweets}　💬 {item.replies}　👁 {item.views}</p>"
            f"<p>{links}</p>"
            "</article>"
        )
    content = "".join(cards) or "<p>近24小时没有通过质量筛选的 AI 新闻事件。</p>"
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>AI 新闻日报</title><style>
body{{font-family:system-ui,sans-serif;max-width:900px;margin:40px auto;padding:0 20px;
background:#f7f8fa;color:#182230}}
header,article{{background:white;border:1px solid #e5e7eb;border-radius:14px;
padding:22px;margin:16px 0}}
h1,h2{{margin:0 0 12px}}h2{{font-size:19px}}.meta{{color:#64748b}}
.category{{color:#2563eb;font-weight:700}}
a{{color:#2563eb;text-decoration:none}}
</style></head><body><header><h1>AI 新闻日报</h1><p>{start} 至 {end}（滚动{report.hours}小时）</p>
<p>去重后事件：{report.item_count} 条</p></header>{content}</body></html>
"""


def render_telegram(report: DailyReport, limit: int = 12) -> str:
    timezone = ZoneInfo(report.timezone_name)
    end = report.window_end.astimezone(timezone).strftime("%Y-%m-%d %H:%M")
    lines = [
        "🤖 AI 新闻日报",
        f"截至 {end}，滚动近{report.hours}小时",
        f"去重后共 {report.item_count} 个事件",
    ]
    for index, item in enumerate(report.items[:limit], start=1):
        publisher = _publisher_label(item)
        lines.extend(
            [
                "",
                f"{index}. [{_CATEGORY_LABELS.get(item.category, item.category)}] {item.title}",
                f"   {publisher}｜质量 {item.quality_score}｜👍{item.likes} 🔁{item.retweets}",
            ]
        )
        if item.tweet_url:
            lines.append(f"   {item.tweet_url}")
    if report.item_count > limit:
        lines.extend(["", f"其余 {report.item_count - limit} 条请查看随附报告文件。"])
    if not report.items:
        lines.extend(["", "近24小时没有通过质量筛选的 AI 新闻事件。"])
    return "\n".join(lines)


def _representative_score(row: TweetObservationRow) -> tuple[int, int, int, float, int]:
    return (
        row.ai_quality_score or 0,
        row.ai_relevance_score or 0,
        int(bool(row.publisher_verified)),
        row.engagement_score,
        row.id,
    )


def _publisher_label(item: DailyReportItem) -> str:
    if item.publisher_handle:
        return f"@{item.publisher_handle}"
    return item.publisher_name or "未知来源"


def _raw_item_links(item: DailyReportItem) -> list[tuple[str, str]]:
    links: list[tuple[str, str]] = []
    if item.tweet_url:
        links.append(("原推文", item.tweet_url))
    for index, url in enumerate(item.related_links[:3], start=1):
        if url != item.tweet_url:
            links.append((f"相关链接{index}", url))
    return links


def _item_links(item: DailyReportItem) -> list[str]:
    return [f"[{label}]({url})" for label, url in _raw_item_links(item)]


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _write_text_atomically(path: Path, content: str) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8", newline="\n")
    temporary.replace(path)

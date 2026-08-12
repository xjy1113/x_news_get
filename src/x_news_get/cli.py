import asyncio
import time
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from x_news_get import __version__
from x_news_get.ai.claude_processor import ClaudeTweetProcessor
from x_news_get.ai.openai_compatible import OpenAICompatibleTweetProcessor
from x_news_get.ai.types import TweetProcessor
from x_news_get.clients.twitter_api45 import TwitterAPI45Client
from x_news_get.collectors.x_api import XAPICollector
from x_news_get.exceptions import TwitterAPIError
from x_news_get.models import FetchResult
from x_news_get.reports import ReportFormat, generate_daily_report
from x_news_get.scanner import (
    ExistingScanProcessingResult,
    ScanCoordinator,
    ScanSummary,
    enrich_existing_scan,
)
from x_news_get.scanner_config import ScanDefinition, load_scan_definition
from x_news_get.settings import Settings, get_settings
from x_news_get.storage.database import Database
from x_news_get.storage.json_store import default_output_path, save_fetch_result

app = typer.Typer(
    name="x-news-get",
    help="通过 RapidAPI Twitter API45 抓取并存储 X 平台 AI 新闻。",
    no_args_is_help=True,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit


@app.callback()
def main(
    version: Annotated[
        bool | None,
        typer.Option("--version", callback=_version_callback, is_eager=True),
    ] = None,
) -> None:
    """X/Twitter AI 新闻采集命令。"""


def _load_settings() -> Settings:
    try:
        return get_settings()
    except ValidationError as exc:
        key_errors = [error for error in exc.errors() if "rapidapi_key" in error.get("loc", ())]
        if key_errors:
            typer.echo("配置错误：请先在 .env 中填写 RAPIDAPI_KEY。", err=True)
        else:
            typer.echo(f"配置错误：{exc}", err=True)
        raise typer.Exit(code=2) from exc


def _load_definition(settings: Settings, config: Path | None) -> ScanDefinition:
    path = config or settings.scanner_config_path
    try:
        return load_scan_definition(path)
    except (OSError, ValueError, ValidationError) as exc:
        typer.echo(f"扫描配置错误：{exc}", err=True)
        raise typer.Exit(code=2) from exc


def _normalize_search_type(value: str) -> str:
    normalized = value.strip().capitalize()
    allowed = {"Latest", "Top", "Media"}
    if normalized not in allowed:
        choices = ", ".join(sorted(allowed))
        raise typer.BadParameter(f"search type must be one of: {choices}")
    return normalized


def _print_result(result: FetchResult, output_path: Path) -> None:
    typer.echo(f"抓取完成：{len(result.tweets)} 条")
    typer.echo(f"API 候选：{result.candidates_received} 条，页数：{result.pages_fetched}")
    typer.echo(f"时间范围：{result.since.isoformat()} 至 {result.collected_at.isoformat()}")
    typer.echo(f"保存位置：{output_path}")
    if result.rate_limit.remaining is not None:
        typer.echo(f"当前限流窗口剩余请求：{result.rate_limit.remaining}")
    if result.rate_limit.quota_remaining is not None:
        typer.echo(f"套餐剩余请求：{result.rate_limit.quota_remaining}")
    for warning in result.warnings:
        typer.echo(f"警告：{warning}", err=True)


def _print_scan_summary(summary: ScanSummary) -> None:
    typer.echo(
        f"扫描 #{summary.scan_id}：{summary.status}；"
        f"来源成功 {summary.source_success_count}，失败 {summary.source_failure_count}"
    )
    typer.echo(
        f"保存 {summary.observation_count} 条观测；"
        f"账号候选 {summary.account_observation_count}，关键词热榜 {summary.keyword_hot_count}"
    )
    typer.echo(f"LLM 处理：{summary.ai_status}")
    if summary.ai_status not in {"disabled", "skipped"}:
        processing_errors = max(
            0,
            summary.observation_count
            - summary.kept_count
            - summary.rejected_count
            - summary.duplicate_count,
        )
        typer.echo(
            f"筛选保留 {summary.kept_count}，淘汰 {summary.rejected_count}，"
            f"重复 {summary.duplicate_count}，处理错误 {processing_errors}，"
            f"关联事件 {summary.event_count}"
        )
    if summary.quota_remaining is not None:
        typer.echo(f"观测到的最低套餐余量：{summary.quota_remaining}")
    for error in summary.errors:
        typer.echo(f"警告：{error}", err=True)


async def _run_search(
    settings: Settings,
    *,
    query: str,
    hours: int,
    pages: int,
    search_type: str,
) -> FetchResult:
    async with TwitterAPI45Client(settings) as client:
        collector = XAPICollector(client)
        return await collector.collect_search(
            query,
            lookback_hours=hours,
            max_pages=pages,
            search_type=search_type,
        )


async def _run_timeline(
    settings: Settings,
    *,
    account: str,
    rest_id: str | None,
    hours: int,
    pages: int,
) -> FetchResult:
    async with TwitterAPI45Client(settings) as client:
        collector = XAPICollector(client)
        return await collector.collect_timeline(
            account,
            rest_id=rest_id,
            lookback_hours=hours,
            max_pages=pages,
        )


def _make_ai_processor(settings: Settings, enabled: bool) -> TweetProcessor | None:
    if not enabled:
        return None
    if settings.has_llm_configuration:
        assert settings.llm_base_url is not None
        assert settings.llm_api_key is not None
        assert settings.llm_model is not None
        return OpenAICompatibleTweetProcessor(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key.get_secret_value(),
            model=settings.llm_model,
            batch_size=settings.llm_batch_size,
            timeout_seconds=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )
    return ClaudeTweetProcessor(
        model=settings.claude_model,
        batch_size=settings.claude_batch_size,
        max_budget_usd_per_batch=settings.claude_max_budget_usd_per_batch,
    )


async def _run_scan_once(
    settings: Settings,
    definition: ScanDefinition,
    *,
    ai_enabled: bool,
    force_quota: bool,
) -> ScanSummary:
    database = Database(settings.database_url)
    processor = _make_ai_processor(settings, ai_enabled)
    try:
        async with TwitterAPI45Client(settings) as client:
            coordinator = ScanCoordinator(
                collector=XAPICollector(client),
                database=database,
                definition=definition,
                ai_processor=processor,
            )
            return await coordinator.run_once(force_quota=force_quota)
    finally:
        if isinstance(processor, OpenAICompatibleTweetProcessor):
            await processor.close()


async def _run_monitor(
    settings: Settings,
    definition: ScanDefinition,
    *,
    ai_enabled: bool,
    force_quota: bool,
) -> None:
    database = Database(settings.database_url)
    processor = _make_ai_processor(settings, ai_enabled)
    try:
        async with TwitterAPI45Client(settings) as client:
            coordinator = ScanCoordinator(
                collector=XAPICollector(client),
                database=database,
                definition=definition,
                ai_processor=processor,
            )
            while True:
                started = time.monotonic()
                try:
                    summary = await coordinator.run_once(force_quota=force_quota)
                    _print_scan_summary(summary)
                except Exception as exc:
                    typer.echo(f"本轮扫描异常：{type(exc).__name__}: {exc}", err=True)
                elapsed = time.monotonic() - started
                wait_seconds = max(0.0, definition.interval_minutes * 60 - elapsed)
                typer.echo(f"下一轮将在约 {wait_seconds / 60:.1f} 分钟后开始。按 Ctrl+C 停止。")
                await asyncio.sleep(wait_seconds)
    finally:
        if isinstance(processor, OpenAICompatibleTweetProcessor):
            await processor.close()


async def _enrich_saved_scan(
    settings: Settings,
    definition: ScanDefinition,
    scan_id: int,
) -> ExistingScanProcessingResult:
    processor = _make_ai_processor(settings, True)
    if processor is None:
        raise RuntimeError("no LLM processor is configured")
    try:
        return await enrich_existing_scan(
            database=Database(settings.database_url),
            definition=definition,
            processor=processor,
            scan_id=scan_id,
        )
    finally:
        if isinstance(processor, OpenAICompatibleTweetProcessor):
            await processor.close()


@app.command()
def search(
    query: Annotated[str, typer.Argument(help="X 搜索词，例如 LLM")],
    hours: Annotated[int, typer.Option("--hours", min=1, max=720)] = 24,
    pages: Annotated[int | None, typer.Option("--pages", min=1, max=100)] = None,
    search_type: Annotated[str, typer.Option("--type")] = "Latest",
    output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
) -> None:
    """抓取一个关键词的近期推文，并保存为原始 JSON。"""
    settings = _load_settings()
    normalized_type = _normalize_search_type(search_type)
    max_pages = pages or settings.max_pages_per_query
    try:
        result = asyncio.run(
            _run_search(
                settings,
                query=query,
                hours=hours,
                pages=max_pages,
                search_type=normalized_type,
            )
        )
    except TwitterAPIError as exc:
        typer.echo(f"抓取失败：{exc}", err=True)
        raise typer.Exit(code=1) from exc
    target = output or default_output_path(result, settings.raw_output_dir)
    saved_path = save_fetch_result(result, target)
    _print_result(result, saved_path)


@app.command()
def timeline(
    account: Annotated[str, typer.Argument(help="X 账号名，可带或不带 @")],
    hours: Annotated[int, typer.Option("--hours", min=1, max=720)] = 24,
    pages: Annotated[int | None, typer.Option("--pages", min=1, max=100)] = None,
    rest_id: Annotated[str | None, typer.Option("--rest-id")] = None,
    output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
) -> None:
    """抓取单个账号的近期时间线，并保存为原始 JSON。"""
    settings = _load_settings()
    max_pages = pages or settings.max_pages_per_account
    try:
        result = asyncio.run(
            _run_timeline(
                settings,
                account=account,
                rest_id=rest_id,
                hours=hours,
                pages=max_pages,
            )
        )
    except TwitterAPIError as exc:
        typer.echo(f"抓取失败：{exc}", err=True)
        raise typer.Exit(code=1) from exc
    target = output or default_output_path(result, settings.raw_output_dir)
    saved_path = save_fetch_result(result, target)
    _print_result(result, saved_path)


@app.command("scan-once")
def scan_once(
    config: Annotated[Path | None, typer.Option("--config")] = None,
    ai: Annotated[bool | None, typer.Option("--ai/--no-ai")] = None,
    force_quota: Annotated[bool, typer.Option("--force-quota")] = False,
) -> None:
    """立即执行一轮全部账号和关键词扫描。"""
    settings = _load_settings()
    definition = _load_definition(settings, config)
    ai_enabled = settings.ai_enabled if ai is None else ai
    try:
        summary = asyncio.run(
            _run_scan_once(
                settings,
                definition,
                ai_enabled=ai_enabled,
                force_quota=force_quota,
            )
        )
    except Exception as exc:
        typer.echo(f"扫描失败：{type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    _print_scan_summary(summary)


@app.command()
def monitor(
    config: Annotated[Path | None, typer.Option("--config")] = None,
    ai: Annotated[bool | None, typer.Option("--ai/--no-ai")] = None,
    force_quota: Annotated[bool, typer.Option("--force-quota")] = False,
) -> None:
    """常驻运行：立即扫描一次，之后按配置间隔持续扫描。"""
    settings = _load_settings()
    definition = _load_definition(settings, config)
    ai_enabled = settings.ai_enabled if ai is None else ai
    estimated_requests = (
        len(definition.accounts) * definition.account_pages
        + len(definition.keywords) * definition.keyword_pages
    )
    typer.echo(
        f"监控已配置为每 {definition.interval_minutes} 分钟扫描；"
        f"单轮最多约 {estimated_requests} 次 X API 请求。"
    )
    try:
        asyncio.run(
            _run_monitor(
                settings,
                definition,
                ai_enabled=ai_enabled,
                force_quota=force_quota,
            )
        )
    except KeyboardInterrupt:
        typer.echo("监控已停止。")


@app.command()
def status(
    scan_id: Annotated[int | None, typer.Option("--scan-id", min=1)] = None,
) -> None:
    """查看最近一轮或指定扫描的数据库状态。"""
    settings = _load_settings()
    database = Database(settings.database_url)
    database.create_schema()
    row = database.get_scan(scan_id) if scan_id is not None else database.latest_scan()
    if row is None:
        typer.echo("数据库中还没有扫描记录。")
        return
    typer.echo(
        f"扫描 #{row.id}：{row.status}；开始 {row.started_at}；完成 {row.completed_at or '-'}"
    )
    typer.echo(
        f"来源成功 {row.source_success_count}，失败 {row.source_failure_count}；"
        f"观测 {row.observation_count}；LLM {row.ai_status}"
    )
    processing_errors = max(
        0,
        row.observation_count - row.kept_count - row.rejected_count - row.duplicate_count,
    )
    typer.echo(
        f"筛选保留 {row.kept_count}，淘汰 {row.rejected_count}，"
        f"重复 {row.duplicate_count}，处理错误 {processing_errors}，"
        f"事件 {row.event_count}"
    )
    if row.message:
        typer.echo(f"信息：{row.message}")


@app.command("enrich-scan")
def enrich_scan(
    scan_id: Annotated[int, typer.Argument(min=1)],
    config: Annotated[Path | None, typer.Option("--config")] = None,
) -> None:
    """对已经保存但尚未处理的扫描调用 LLM，并执行过滤、去重和事件聚合。"""
    settings = _load_settings()
    definition = _load_definition(settings, config)
    try:
        result = asyncio.run(_enrich_saved_scan(settings, definition, scan_id))
    except Exception as exc:
        typer.echo(f"处理失败：{type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    summary = result.processing
    typer.echo(f"扫描 #{scan_id} LLM 处理：{result.ai_status}")
    typer.echo(
        f"保留 {summary.kept_count}，淘汰 {summary.rejected_count}，"
        f"重复 {summary.duplicate_count}，事件 {summary.event_count}，"
        f"新增事件 {summary.new_event_count}"
    )
    for error in result.errors:
        typer.echo(f"警告：{error}", err=True)


@app.command()
def events(
    limit: Annotated[int, typer.Option("--limit", min=1, max=500)] = 30,
    category: Annotated[str | None, typer.Option("--category")] = None,
) -> None:
    """查看去重聚合后的活跃新闻事件。"""
    settings = _load_settings()
    database = Database(settings.database_url)
    database.create_schema()
    rows = database.active_events(limit=limit * 2 if category else limit)
    if category:
        rows = [row for row in rows if row.category == category][:limit]
    if not rows:
        typer.echo("还没有符合条件的新闻事件。")
        return
    for row in rows[:limit]:
        typer.echo(
            f"#{row.id} [{row.category}] {row.title} "
            f"（观测 {row.observation_count}，质量 {row.max_quality_score}）"
        )


@app.command()
def report(
    hours: Annotated[int, typer.Option("--hours", min=1, max=168)] = 24,
    limit: Annotated[int, typer.Option("--limit", min=1, max=200)] = 30,
    formats: Annotated[str, typer.Option("--formats")] = "markdown,json,html",
    output_dir: Annotated[Path | None, typer.Option("--output-dir")] = None,
) -> None:
    """生成滚动时间窗口内的 Markdown、JSON 和 HTML AI 新闻报告。"""
    settings = _load_settings()
    selected = {item.strip().lower() for item in formats.split(",") if item.strip()}
    allowed: set[ReportFormat] = {"markdown", "json", "html"}
    invalid = selected - allowed
    if invalid or not selected:
        typer.echo(
            "报告格式错误：仅支持 markdown、json、html，可用逗号分隔。",
            err=True,
        )
        raise typer.Exit(code=2)
    generated = generate_daily_report(
        Database(settings.database_url),
        output_dir=output_dir or settings.report_output_dir,
        formats={item for item in allowed if item in selected},
        hours=hours,
        limit=limit,
        timezone_name=settings.app_timezone,
    )
    typer.echo(f"报告生成完成：近 {hours} 小时共 {generated.report.item_count} 个去重事件。")
    for format_name, path in generated.files.items():
        typer.echo(f"{format_name}: {path.resolve()}")


@app.command("telegram")
def telegram_service() -> None:
    """启动内置 Telegram AI 聊天与日报服务。"""
    settings = _load_settings()
    if not settings.has_telegram_configuration:
        typer.echo("配置错误：请先在 .env 中填写 TELEGRAM_BOT_TOKEN。", err=True)
        raise typer.Exit(code=2)
    from x_news_get.telegram_bot import run_telegram_bot

    run_telegram_bot(settings)

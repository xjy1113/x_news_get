from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from telegram import BotCommand, Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from x_news_get.assistant import (
    ClaudeChatService,
    validate_daily_time,
    validate_report_limit,
)
from x_news_get.reports import (
    GeneratedReport,
    ReportFormat,
    generate_daily_report,
    render_telegram,
)
from x_news_get.settings import Settings
from x_news_get.storage.database import DailyReportPreferenceRow, Database

MAX_TELEGRAM_MESSAGE_LENGTH = 4_096
type TelegramApplication = Application[Any, Any, Any, Any, Any, Any]

BOT_COMMANDS = (
    BotCommand("chat", "和 AI 聊天，也可以直接发送文字"),
    BotCommand("new", "清除当前短期对话上下文"),
    BotCommand("remember", "保存长期记忆：名称 内容"),
    BotCommand("memories", "查看长期记忆"),
    BotCommand("forget", "删除长期记忆：名称"),
    BotCommand("memory_status", "查看长短期记忆状态"),
    BotCommand("ainews", "立即发送近24小时 AI 日报"),
    BotCommand("ainews_time", "设置日报时间：08:30"),
    BotCommand("ainews_on", "启用自动日报"),
    BotCommand("ainews_off", "暂停自动日报"),
    BotCommand("ainews_limit", "设置日报最多事件数"),
    BotCommand("ainews_status", "查看日报设置"),
    BotCommand("chatid", "查看当前聊天 ID"),
    BotCommand("help", "查看命令帮助"),
)


def seconds_until_next_run(
    *,
    daily_time: str,
    timezone_name: str,
    now: datetime | None = None,
) -> float:
    timezone = ZoneInfo(timezone_name)
    current = now.astimezone(timezone) if now else datetime.now(timezone)
    hour, minute = (int(part) for part in daily_time.split(":"))
    next_run = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if next_run <= current:
        next_run += timedelta(days=1)
    return max(0.0, (next_run - current).total_seconds())


class TelegramAINewsBot:
    """Telegram commands, Claude chat, persistent memory and daily reports."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.database = Database(settings.database_url)
        self.chat_service = ClaudeChatService(settings, self.database)
        self._report_lock = asyncio.Lock()
        self._schedule_changed = asyncio.Event()
        self._daily_task: asyncio.Task[None] | None = None
        self._runtime_chat_id: int | None = None

    def _authorized(self, chat_id: int) -> bool:
        return self.settings.telegram_user_id in {None, chat_id}

    async def _reject_if_unauthorized(self, update: Update) -> bool:
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None or self._authorized(chat.id):
            return False
        await message.reply_text("抱歉，你没有权限使用这个机器人。")
        return True

    def _target_chat_id(self, request_chat_id: int) -> int:
        return self.settings.telegram_chat_id or request_chat_id

    def _preferences(self, chat_id: int) -> DailyReportPreferenceRow:
        return self.database.daily_report_preferences(
            chat_id,
            default_enabled=self.settings.telegram_daily_enabled,
            default_time=self.settings.telegram_daily_time,
            default_timezone=self.settings.app_timezone,
            default_limit=self.settings.telegram_report_limit,
        )

    def _update_preferences(
        self,
        chat_id: int,
        *,
        enabled: bool | None = None,
        daily_time: str | None = None,
        report_limit: int | None = None,
    ) -> DailyReportPreferenceRow:
        return self.database.update_daily_report_preferences(
            chat_id,
            default_enabled=self.settings.telegram_daily_enabled,
            default_time=self.settings.telegram_daily_time,
            default_timezone=self.settings.app_timezone,
            default_limit=self.settings.telegram_report_limit,
            enabled=enabled,
            daily_time=daily_time,
            report_limit=report_limit,
        )

    def _generate_report(self, preferences: DailyReportPreferenceRow) -> GeneratedReport:
        return generate_daily_report(
            self.database,
            output_dir=self.settings.report_output_dir,
            formats={"markdown", "json", "html"},
            hours=24,
            limit=preferences.report_limit,
            timezone_name=preferences.timezone_name,
        )

    async def send_report(
        self,
        application: TelegramApplication,
        chat_id: int,
    ) -> GeneratedReport:
        async with self._report_lock:
            generated = await asyncio.to_thread(self._generate_report, self._preferences(chat_id))
            summary = render_telegram(generated.report)
            for index in range(0, len(summary), MAX_TELEGRAM_MESSAGE_LENGTH):
                await application.bot.send_message(
                    chat_id=chat_id,
                    text=summary[index : index + MAX_TELEGRAM_MESSAGE_LENGTH],
                    disable_web_page_preview=True,
                )
            ordered_formats: tuple[ReportFormat, ...] = ("markdown", "json", "html")
            for format_name in ordered_formats:
                path = generated.files.get(format_name)
                if path is None:
                    continue
                with path.open("rb") as document:
                    await application.bot.send_document(
                        chat_id=chat_id,
                        document=document,
                        filename=path.name,
                        caption=f"近24小时 AI 新闻日报（{format_name}）",
                    )
            return generated

    async def _ask_and_reply(self, update: Update, prompt: str) -> None:
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None:
            return
        try:
            response = await self.chat_service.ask(chat.id, prompt)
        except Exception:
            logging.exception("Claude Agent SDK 调用失败")
            await message.reply_text("调用 AI 失败，请查看程序终端中的错误信息。")
            return
        for index in range(0, len(response), MAX_TELEGRAM_MESSAGE_LENGTH):
            await message.reply_text(response[index : index + MAX_TELEGRAM_MESSAGE_LENGTH])

    async def handle_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        del context
        if await self._reject_if_unauthorized(update):
            return
        if update.effective_message:
            await update.effective_message.reply_text(
                "我是 X AI 新闻与聊天助手。直接发送文字即可聊天。\n\n"
                "/chat 问题 — 和 AI 聊天\n"
                "/new — 清除短期上下文\n"
                "/remember 名称 内容 — 保存长期记忆\n"
                "/memories — 查看长期记忆\n"
                "/ainews — 立即生成近24小时 AI 日报\n"
                "/ainews_time 08:30 — 修改每日发送时间\n"
                "/ainews_status — 查看日报设置"
            )

    async def handle_chatid(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        del context
        if await self._reject_if_unauthorized(update):
            return
        if update.effective_message and update.effective_chat:
            await update.effective_message.reply_text(f"你的聊天 ID 是：{update.effective_chat.id}")

    async def handle_chat(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update):
            return
        args = context.args or []
        prompt = " ".join(args).strip()
        if not prompt:
            if update.effective_message:
                await update.effective_message.reply_text("用法：/chat 你想问的问题")
            return
        await self._ask_and_reply(update, prompt)

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        del context
        if await self._reject_if_unauthorized(update):
            return
        message = update.effective_message
        if message is not None and message.text:
            await self._ask_and_reply(update, message.text)

    async def handle_new(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        del context
        if await self._reject_if_unauthorized(update):
            return
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None:
            return
        await self.chat_service.reset(chat.id)
        await message.reply_text("短期对话上下文已清除，长期记忆仍然保留。")

    async def handle_remember(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update):
            return
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None:
            return
        args = context.args or []
        if len(args) < 2:
            await message.reply_text("用法：/remember 称呼 我喜欢被称为小宇")
            return
        try:
            key, value = self.chat_service.remember(
                chat.id,
                args[0],
                " ".join(args[1:]),
            )
        except ValueError as exc:
            await message.reply_text(str(exc))
            return
        await message.reply_text(f"已记住 [{key}]：{value}")

    async def handle_memories(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        del context
        if await self._reject_if_unauthorized(update):
            return
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None:
            return
        memories = self.database.assistant_memories(chat.id)
        if not memories:
            await message.reply_text("目前没有长期记忆。使用 /remember 名称 内容 来保存。")
            return
        text = "长期记忆：\n" + "\n".join(
            f"- [{row.memory_key}] {row.memory_value}" for row in memories
        )
        for index in range(0, len(text), MAX_TELEGRAM_MESSAGE_LENGTH):
            await message.reply_text(text[index : index + MAX_TELEGRAM_MESSAGE_LENGTH])

    async def handle_forget(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update):
            return
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None:
            return
        args = context.args or []
        if len(args) != 1:
            await message.reply_text("用法：/forget 记忆名称")
            return
        try:
            deleted = self.chat_service.forget(chat.id, args[0])
        except ValueError as exc:
            await message.reply_text(str(exc))
            return
        result = "已删除" if deleted else "没有找到"
        await message.reply_text(f"{result}长期记忆 [{args[0]}]。")

    async def handle_memory_status(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        del context
        if await self._reject_if_unauthorized(update):
            return
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None:
            return
        session_state = (
            "已建立，可在程序重启后续聊"
            if self.database.get_assistant_session(chat.id)
            else "尚未建立"
        )
        memory_count = len(self.database.assistant_memories(chat.id))
        await message.reply_text(
            f"短期 Claude 会话：{session_state}\n"
            f"长期记忆：{memory_count} 条\n"
            "只有 /remember 明确提交的内容才会进入长期记忆。"
        )

    async def handle_ai_news(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update):
            return
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None:
            return
        await message.reply_text("正在生成近24小时 AI 新闻日报……")
        try:
            await self.send_report(context.application, chat.id)
        except Exception as exc:
            logging.exception("AI 新闻日报生成或发送失败")
            await message.reply_text(f"日报生成或发送失败：{type(exc).__name__}: {exc}")

    async def handle_ai_news_status(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        del context
        if await self._reject_if_unauthorized(update):
            return
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None:
            return
        target = self._target_chat_id(chat.id)
        preferences = self._preferences(target)
        state = "已启用" if preferences.daily_enabled else "已关闭"
        await message.reply_text(
            f"AI 新闻日报自动发送：{state}\n"
            f"发送时间：每天 {preferences.daily_time}（{preferences.timezone_name}）\n"
            f"聊天 ID：{target}\n"
            f"内容窗口：最近24小时\n"
            f"最多事件：{preferences.report_limit}"
        )

    async def handle_ai_news_time(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        if await self._reject_if_unauthorized(update):
            return
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None:
            return
        args = context.args or []
        if len(args) != 1:
            await message.reply_text("用法：/ainews_time 08:30")
            return
        try:
            daily_time = validate_daily_time(args[0])
        except ValueError as exc:
            await message.reply_text(str(exc))
            return
        target = self._target_chat_id(chat.id)
        preferences = self._update_preferences(target, daily_time=daily_time)
        self._schedule_changed.set()
        await self._ensure_scheduler(context.application, target)
        await message.reply_text(f"日报发送时间已改为每天 {preferences.daily_time}，已立即生效。")

    async def handle_ai_news_on(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        if await self._reject_if_unauthorized(update):
            return
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None:
            return
        target = self._target_chat_id(chat.id)
        preferences = self._update_preferences(target, enabled=True)
        self._schedule_changed.set()
        await self._ensure_scheduler(context.application, target)
        await message.reply_text(f"自动日报已启用，每天 {preferences.daily_time} 发送。")

    async def handle_ai_news_off(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        del context
        if await self._reject_if_unauthorized(update):
            return
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None:
            return
        self._update_preferences(self._target_chat_id(chat.id), enabled=False)
        self._schedule_changed.set()
        await message.reply_text("自动日报已暂停，仍可使用 /ainews 手动生成。")

    async def handle_ai_news_limit(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        if await self._reject_if_unauthorized(update):
            return
        message = update.effective_message
        chat = update.effective_chat
        if message is None or chat is None:
            return
        args = context.args or []
        if len(args) != 1:
            await message.reply_text("用法：/ainews_limit 30（范围 1-100）")
            return
        try:
            report_limit = validate_report_limit(int(args[0]))
        except ValueError as exc:
            await message.reply_text(str(exc))
            return
        preferences = self._update_preferences(
            self._target_chat_id(chat.id),
            report_limit=report_limit,
        )
        await message.reply_text(f"日报最多事件数已设置为 {preferences.report_limit}。")

    async def _daily_loop(
        self,
        application: TelegramApplication,
        chat_id: int,
    ) -> None:
        logging.info("AI 新闻日报动态调度已启动：目标聊天 %s", chat_id)
        while True:
            try:
                preferences = self._preferences(chat_id)
                self._schedule_changed.clear()
                if not preferences.daily_enabled:
                    await self._schedule_changed.wait()
                    continue
                delay = seconds_until_next_run(
                    daily_time=preferences.daily_time,
                    timezone_name=preferences.timezone_name,
                )
                try:
                    await asyncio.wait_for(self._schedule_changed.wait(), timeout=delay)
                    continue
                except TimeoutError:
                    pass
                for attempt in range(3):
                    try:
                        if not self._preferences(chat_id).daily_enabled:
                            break
                        await self.send_report(application, chat_id)
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        if attempt >= 2:
                            raise
                        logging.exception("AI 新闻日报发送失败，60秒后重试")
                        await asyncio.sleep(60)
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.exception("AI 新闻日报自动发送失败")
                await asyncio.sleep(60)

    async def _ensure_scheduler(
        self,
        application: TelegramApplication,
        chat_id: int,
    ) -> None:
        if (
            self._daily_task is not None
            and not self._daily_task.done()
            and self._runtime_chat_id == chat_id
        ):
            return
        if self._daily_task is not None and not self._daily_task.done():
            self._daily_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._daily_task
        self._runtime_chat_id = chat_id
        self._daily_task = asyncio.create_task(
            self._daily_loop(application, chat_id),
            name="x-news-get-daily-report",
        )

    async def post_init(self, application: TelegramApplication) -> None:
        self.database.create_schema()
        try:
            await application.bot.set_my_commands(BOT_COMMANDS)
        except Exception:
            logging.exception("Telegram 命令菜单更新失败，不影响 Bot 继续运行")
        target = self.settings.telegram_chat_id or self.settings.telegram_user_id
        if target is not None:
            await self._ensure_scheduler(application, target)

    async def post_shutdown(self, application: TelegramApplication) -> None:
        del application
        if self._daily_task is not None:
            self._daily_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._daily_task
        self._daily_task = None
        self.chat_service.clear_runtime_sessions()

    def build_application(self) -> TelegramApplication:
        token = self.settings.telegram_bot_token
        if token is None or not token.get_secret_value().strip():
            raise RuntimeError("请先配置 TELEGRAM_BOT_TOKEN")
        application = (
            ApplicationBuilder()
            .token(token.get_secret_value())
            .post_init(self.post_init)
            .post_shutdown(self.post_shutdown)
            .build()
        )
        application.add_handler(CommandHandler("start", self.handle_start))
        application.add_handler(CommandHandler("help", self.handle_start))
        application.add_handler(CommandHandler("chatid", self.handle_chatid))
        application.add_handler(CommandHandler("chat", self.handle_chat))
        application.add_handler(CommandHandler("new", self.handle_new))
        application.add_handler(CommandHandler("remember", self.handle_remember))
        application.add_handler(CommandHandler("memories", self.handle_memories))
        application.add_handler(CommandHandler("forget", self.handle_forget))
        application.add_handler(CommandHandler("memory_status", self.handle_memory_status))
        application.add_handler(CommandHandler("ainews", self.handle_ai_news))
        application.add_handler(CommandHandler("ainews_time", self.handle_ai_news_time))
        application.add_handler(CommandHandler("ainews_on", self.handle_ai_news_on))
        application.add_handler(CommandHandler("ainews_off", self.handle_ai_news_off))
        application.add_handler(CommandHandler("ainews_limit", self.handle_ai_news_limit))
        application.add_handler(CommandHandler("ainews_status", self.handle_ai_news_status))
        application.add_handler(
            MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_message)
        )
        return application

    def run(self) -> None:
        self.build_application().run_polling()


def run_telegram_bot(settings: Settings) -> None:
    TelegramAINewsBot(settings).run()

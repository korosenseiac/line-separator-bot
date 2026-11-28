"""Entrypoint for Telegram Video Line Separator Bot."""

import logging
import sys
from typing import Tuple
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, filters

from bot.config import config
from bot.converter import is_ffmpeg_available
from bot.mtproto import get_mtproto_status
from bot.handlers import (
    handle_help,
    handle_incoming_message,
    handle_start,
    handle_status,
    handle_style,
    handle_update,
)

# Configure logging
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=getattr(logging, config.log_level, logging.INFO),
)
# Silence noisy httpx INFO logs so BOT_TOKEN in request URLs is never printed to logs
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("bot")


def _resolve_bot_api_urls(base_url: str, file_url: str = "") -> Tuple[str, str]:
    """Normalize custom/local Bot API URLs for ``ApplicationBuilder``."""
    cleaned_base = base_url.strip().rstrip("/")
    if cleaned_base.endswith("/bot"):
        resolved_base = cleaned_base
        root = cleaned_base[:-4]
    else:
        resolved_base = f"{cleaned_base}/bot"
        root = cleaned_base

    cleaned_file = file_url.strip().rstrip("/")
    if cleaned_file:
        resolved_file = cleaned_file if cleaned_file.endswith("/bot") else f"{cleaned_file}/bot"
    else:
        resolved_file = f"{root}/file/bot"

    return resolved_base, resolved_file


def main() -> None:
    """Initialize and run the Telegram bot."""
    if not config.bot_token or "ABCdefGh" in config.bot_token:
        logger.error(
            "CRITICAL: BOT_TOKEN is not configured! Please provide a valid Telegram bot token "
            "in your .env file or environment variables."
        )
        sys.exit(1)

    logger.info("Initializing Telegram Video Line Separator Bot...")
    logger.info(f"Bot Mode: {config.bot_mode}")
    logger.info(f"Default Style: {config.separator_style}")
    logger.info(f"Whitelisted Chats: {list(config.allowed_chat_ids) if config.allowed_chat_ids else 'All'}")
    mtproto_ok, mtproto_reason = get_mtproto_status()
    logger.info(
        f"MP4 Auto-Convert: {config.convert_non_mp4_to_mp4} "
        f"(FFmpeg available: {is_ffmpeg_available()}, "
        f"Local Bot API 2GB mode: {config.bot_api_local_mode}, "
        f"Built-in MTProto 2GB mode: {mtproto_ok} [{mtproto_reason}])"
    )

    # Build Telegram Bot application
    builder = (
        ApplicationBuilder()
        .token(config.bot_token)
        .read_timeout(config.telegram_media_timeout_sec)
        .write_timeout(config.telegram_media_timeout_sec)
        .media_write_timeout(config.telegram_media_timeout_sec)
    )
    if config.bot_api_base_url:
        resolved_base, resolved_file = _resolve_bot_api_urls(
            config.bot_api_base_url,
            config.bot_api_file_url,
        )
        builder = builder.base_url(resolved_base).base_file_url(resolved_file)
        logger.info(f"Using custom Bot API server: {resolved_base}")
    if config.bot_api_local_mode:
        builder = builder.local_mode(True)

    app = builder.build()

    # Register command handlers
    app.add_handler(CommandHandler("start", handle_start))
    app.add_handler(CommandHandler("help", handle_help))
    app.add_handler(CommandHandler("style", handle_style))
    app.add_handler(CommandHandler("status", handle_status))
    app.add_handler(CommandHandler("update", handle_update))

    # Catch all non-command messages to handle videos and update chat timeline state
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_incoming_message))

    logger.info("Starting bot polling... Press Ctrl+C to stop.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()

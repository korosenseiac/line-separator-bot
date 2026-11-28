"""Optional lightweight MTProto (Telethon) helper for 2 GB video transfers.

Telegram's public cloud Bot API (``api.telegram.org``) hard-limits bots to
20 MB downloads and 50 MB uploads. Setting ``TELEGRAM_API_ID`` and
``TELEGRAM_API_HASH`` (from https://my.telegram.org) in ``.env`` enables this
lightweight built-in MTProto fallback (~15-25 MB RAM, zero Docker, chunked
disk streaming) so the bot can download and upload converted MP4 videos up to
2 GB directly on a low-RAM VPS, including into Forum Topics.
"""

import asyncio
import logging
import weakref
from pathlib import Path
from typing import Any, Optional

from bot.config import config

try:  # pragma: no cover - optional dependency
    from telethon import TelegramClient
    from telethon.tl.types import DocumentAttributeVideo

    TELETHON_AVAILABLE = True
except ImportError:  # pragma: no cover
    TelegramClient = None  # type: ignore[assignment]
    DocumentAttributeVideo = None  # type: ignore[assignment]
    TELETHON_AVAILABLE = False

logger = logging.getLogger(__name__)

_loop_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Any]" = weakref.WeakKeyDictionary()
_loop_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()


def is_mtproto_configured() -> bool:
    """Return True if ``TELEGRAM_API_ID`` & ``TELEGRAM_API_HASH`` are configured."""
    return bool(
        config.telegram_api_id
        and config.telegram_api_hash
        and config.bot_token
        and not config.bot_api_local_mode
    )


def is_mtproto_available() -> bool:
    """Return True if Telethon is installed and MTProto credentials are configured."""
    return TELETHON_AVAILABLE and is_mtproto_configured()


def _get_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _loop_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _loop_locks[loop] = lock
    return lock


async def get_mtproto_client() -> Any:
    """Return a connected Telethon bot-token client bound to the current event loop."""
    if not is_mtproto_available():
        raise RuntimeError(
            "MTProto (Telethon) is not available. Install telethon and set "
            "TELEGRAM_API_ID and TELEGRAM_API_HASH in .env."
        )

    loop = asyncio.get_running_loop()
    async with _get_lock():
        client = _loop_clients.get(loop)
        if client is not None and client.is_connected():
            return client

        client = TelegramClient(
            config.mtproto_session_path,
            config.telegram_api_id,
            config.telegram_api_hash,
        )
        await client.start(bot_token=config.bot_token)
        _loop_clients[loop] = client
        logger.info("Connected built-in MTProto (Telethon) client for 2 GB media transfers.")
        return client


async def download_message_media_mtproto(
    chat_id: int,
    message_id: int,
    dest_path: Path,
) -> Path:
    """Stream a Telegram message's media (up to 2 GB) straight to ``dest_path``."""
    client = await get_mtproto_client()
    msg = await client.get_messages(chat_id, ids=message_id)
    if not msg or not getattr(msg, "media", None):
        raise RuntimeError(f"MTProto could not fetch media for message {message_id} in chat {chat_id}.")

    downloaded = await client.download_media(msg, file=str(dest_path))
    if not downloaded:
        raise RuntimeError(f"MTProto download returned empty result for message {message_id}.")

    out = Path(downloaded)
    if not out.is_file() or out.stat().st_size == 0:
        raise RuntimeError(f"MTProto downloaded file is missing or empty: {out}")
    return out


async def upload_video_mtproto(
    chat_id: int,
    video_path: Path,
    *,
    message_thread_id: Optional[int] = None,
    caption: Optional[str] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    duration: Optional[int] = None,
    thumbnail_path: Optional[Path] = None,
    has_spoiler: bool = False,
) -> int:
    """Stream a converted MP4 (up to 2 GB) straight from disk to Telegram (topic-aware)."""
    client = await get_mtproto_client()
    attributes = [
        DocumentAttributeVideo(
            duration=int(duration or 0),
            w=int(width or 0),
            h=int(height or 0),
            supports_streaming=True,
        )
    ]
    kwargs = {
        "caption": caption or "",
        "supports_streaming": True,
        "attributes": attributes,
    }
    if message_thread_id is not None:
        kwargs["reply_to"] = message_thread_id
    if thumbnail_path is not None and thumbnail_path.is_file():
        kwargs["thumb"] = str(thumbnail_path)

    if has_spoiler:
        try:
            sent = await client.send_file(chat_id, str(video_path), spoiler=True, **kwargs)
            return sent.id
        except TypeError:
            pass

    sent = await client.send_file(chat_id, str(video_path), **kwargs)
    return sent.id

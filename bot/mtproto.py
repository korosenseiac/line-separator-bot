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
from typing import Any, Optional, Tuple

from bot.config import config

try:  # pragma: no cover - optional dependency
    from telethon import TelegramClient
    from telethon.tl.functions.channels import GetChannelsRequest
    from telethon.tl.types import (
        DocumentAttributeFilename,
        DocumentAttributeVideo,
        InputChannel,
        InputPeerChannel,
    )

    TELETHON_AVAILABLE = True
except ImportError:  # pragma: no cover
    TelegramClient = None  # type: ignore[assignment]
    GetChannelsRequest = None  # type: ignore[assignment]
    DocumentAttributeFilename = None  # type: ignore[assignment]
    DocumentAttributeVideo = None  # type: ignore[assignment]
    InputChannel = None  # type: ignore[assignment]
    InputPeerChannel = None  # type: ignore[assignment]
    TELETHON_AVAILABLE = False

logger = logging.getLogger(__name__)

_loop_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Any]" = weakref.WeakKeyDictionary()
_loop_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()


def get_mtproto_status() -> Tuple[bool, str]:
    """Return ``(available, reason)`` explaining exact MTProto readiness."""
    if config.bot_api_local_mode:
        return False, "disabled because BOT_API_LOCAL_MODE=true"
    if not TELETHON_AVAILABLE:
        return (
            False,
            "telethon is not installed in this Python environment "
            "(run: /opt/line-separator-bot/venv/bin/pip install telethon cryptg)",
        )
    if not config.telegram_api_id:
        return False, "TELEGRAM_API_ID is missing or invalid in .env"
    if not config.telegram_api_hash:
        return False, "TELEGRAM_API_HASH is missing in .env"
    if not config.bot_token:
        return False, "BOT_TOKEN is missing"
    return True, "ready"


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
    return get_mtproto_status()[0]


def _get_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _loop_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _loop_locks[loop] = lock
    return lock


async def get_mtproto_client() -> Any:
    """Return a connected Telethon bot-token client bound to the current event loop."""
    available, reason = get_mtproto_status()
    if not available:
        raise RuntimeError(f"MTProto (Telethon) is not available: {reason}")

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


async def _resolve_peer(
    client: Any,
    chat_id: int,
    chat_username: Optional[str] = None,
) -> Any:
    """Resolve a chat/supergroup entity even on a fresh bot session cache."""
    try:
        return await client.get_input_entity(chat_id)
    except ValueError:
        if chat_username:
            try:
                return await client.get_input_entity(chat_username)
            except Exception:
                pass

        chat_str = str(chat_id)
        if chat_str.startswith("-100") and GetChannelsRequest is not None:
            channel_id = int(chat_str[4:])
            res = await client(GetChannelsRequest([InputChannel(channel_id, 0)]))
            if getattr(res, "chats", None):
                ch = res.chats[0]
                return InputPeerChannel(ch.id, ch.access_hash)
        raise


async def download_message_media_mtproto(
    chat_id: int,
    message_id: int,
    dest_path: Path,
    *,
    chat_username: Optional[str] = None,
) -> Path:
    """Stream a Telegram message's media (up to 2 GB) straight to ``dest_path``."""
    client = await get_mtproto_client()
    peer = await _resolve_peer(client, chat_id, chat_username=chat_username)
    msg = await client.get_messages(peer, ids=message_id)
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
    filename: Optional[str] = None,
    chat_username: Optional[str] = None,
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
    peer = await _resolve_peer(client, chat_id, chat_username=chat_username)
    attributes = [
        DocumentAttributeVideo(
            duration=int(duration or 0),
            w=int(width or 0),
            h=int(height or 0),
            supports_streaming=True,
        )
    ]
    if filename and DocumentAttributeFilename is not None:
        attributes.append(DocumentAttributeFilename(file_name=filename))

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
            sent = await client.send_file(peer, str(video_path), spoiler=True, **kwargs)
            return sent.id
        except TypeError:
            pass

    sent = await client.send_file(peer, str(video_path), **kwargs)
    return sent.id

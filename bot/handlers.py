"""Message handlers and business logic for Telegram Video Line Separator Bot."""

import asyncio
import html
import logging
import shutil
import sys
import tempfile
import time
import weakref
from datetime import timedelta
from pathlib import Path
from typing import Awaitable, Callable, Dict, List, Optional, Set, Tuple

from telegram import ChatMember, InputMediaVideo, Message, Update
from telegram.constants import ChatType, ParseMode
from telegram.error import BadRequest, RetryAfter
from telegram.ext import ContextTypes

from bot.config import config
from bot.converter import (
    ConversionError,
    ConversionResult,
    FileTooLargeForApiError,
    InsufficientDiskSpaceError,
    STANDARD_BOT_API_UPLOAD_LIMIT_BYTES,
    VIDEO_EXTENSIONS,
    extract_video_media,
    is_ffmpeg_available,
    needs_mp4_conversion,
    prepare_mp4_for_message,
)
from bot.mtproto import get_mtproto_status, is_mtproto_available, upload_video_mtproto
from bot.styles import get_available_styles, get_separators

logger = logging.getLogger(__name__)

# In-memory runtime state per chat
# chat_id -> {"last_was_separator": bool, "last_was_separator_by_thread": {thread_id: bool}, "style": str}
_chat_state: Dict[int, Dict] = {}
# chat_id -> human-readable summary of the most recent conversion attempt (shown in /status)
_last_conversion_status: Dict[int, str] = {}
# Event-loop-scoped per-(chat, thread) locks so concurrent album flushes and single videos
# in the same topic never interleave their [top] -> [video] -> [bottom] sequences.
_chat_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[Tuple[int, Optional[int]], asyncio.Lock]]" = (
    weakref.WeakKeyDictionary()
)


def get_message_thread_id(message: Optional[Message]) -> Optional[int]:
    """Return the forum topic thread ID for non-General forum topics, else ``None``."""
    if not message:
        return None
    thread_id = getattr(message, "message_thread_id", None)
    if not isinstance(thread_id, int):
        return None
    if getattr(message, "is_topic_message", False) is True:
        return thread_id
    chat = getattr(message, "chat", None)
    if getattr(chat, "is_forum", False) is True and thread_id > 1:
        return thread_id
    return None


def _thread_kwargs(message_thread_id: Optional[int]) -> Dict:
    """Return ``{'message_thread_id': id}`` only when posting inside a named forum topic."""
    if message_thread_id is not None:
        return {"message_thread_id": message_thread_id}
    return {}


def _get_chat_lock(chat_id: int, message_thread_id: Optional[int] = None) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _chat_locks.setdefault(loop, {})
    key = (chat_id, message_thread_id)
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    return lock


def _get_chat_state(chat_id: int) -> Dict:
    if chat_id not in _chat_state:
        _chat_state[chat_id] = {
            "last_was_separator": False,
            "last_was_separator_by_thread": {},
            "style": config.separator_style,
        }
    return _chat_state[chat_id]


def is_last_separator(chat_id: int, message_thread_id: Optional[int] = None) -> bool:
    state = _get_chat_state(chat_id)
    by_thread = state.setdefault("last_was_separator_by_thread", {})
    if message_thread_id in by_thread:
        return by_thread[message_thread_id]
    if message_thread_id is None:
        return state.get("last_was_separator", False)
    return False


def set_last_separator(
    chat_id: int,
    status: bool,
    message_thread_id: Optional[int] = None,
) -> None:
    state = _get_chat_state(chat_id)
    state.setdefault("last_was_separator_by_thread", {})[message_thread_id] = status
    if message_thread_id is None:
        state["last_was_separator"] = status


def get_chat_style(chat_id: int) -> str:
    return _get_chat_state(chat_id).get("style", config.separator_style)


def set_chat_style(chat_id: int, style: str) -> None:
    _get_chat_state(chat_id)["style"] = style


def get_active_separators_for_chat(chat_id: int) -> tuple[str, str]:
    style = get_chat_style(chat_id)
    return get_separators(
        style_name=style,
        custom_top=config.custom_separator_top,
        custom_bottom=config.custom_separator_bottom,
    )


def is_video_message(message: Message) -> bool:
    """Determine if a message is a video post according to configuration."""
    if not message:
        return False

    # 1. Standard video post or forwarded video
    if message.video:
        return True

    # 2. Round video note
    if config.include_video_notes and message.video_note:
        return True

    # 3. Animation / GIF
    if config.include_animations and message.animation:
        return True

    # 4. Video sent as uncompressed document
    if config.include_video_documents and message.document:
        doc = message.document
        mime = (doc.mime_type or "").lower()
        file_name = (doc.file_name or "").lower()
        if mime.startswith("video/") or any(file_name.endswith(ext) for ext in VIDEO_EXTENSIONS):
            return True

    return False


def is_chat_allowed(chat_id: int) -> bool:
    """Check if the chat is allowed by ALLOWED_CHAT_IDS whitelist (if configured)."""
    if not config.allowed_chat_ids:
        return True
    return chat_id in config.allowed_chat_ids


async def is_user_admin(chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Check if a user is an administrator or creator of the chat."""
    try:
        member = await context.bot.get_chat_member(chat_id, user_id)
        return member.status in (ChatMember.ADMINISTRATOR, ChatMember.OWNER)
    except Exception as e:
        logger.debug(f"Failed to check admin status for user {user_id} in chat {chat_id}: {e}")
        return False


# ==============================================================================
# Safe Telegram API wrappers
# ==============================================================================

# ------------------------------------------------------------------------------
# Flood control (HTTP 429 / RetryAfter) handling, call pacing & permission cache
# ------------------------------------------------------------------------------

# chat_id -> monotonic() deadline until which Telegram asked us to wait
_flood_until: Dict[int, float] = {}
# chat_id -> monotonic() timestamp of our last paced (outgoing message) API call
_last_call_at: Dict[int, float] = {}
# chat_id -> (monotonic() expiry, can_delete_messages)
_permission_cache: Dict[int, tuple] = {}


def _retry_after_seconds(error: RetryAfter) -> float:
    """Return the delay requested by a ``RetryAfter`` error as float seconds."""
    retry_after = error.retry_after
    if isinstance(retry_after, timedelta):
        return max(0.0, retry_after.total_seconds())
    try:
        return max(0.0, float(retry_after))
    except (TypeError, ValueError):
        return 0.0


async def _await_flood_window(chat_id: int) -> None:
    """Sleep until a known flood-control window for this chat has expired.

    A Telegram 429 response states exactly how long the bot must wait. That
    deadline is remembered per chat, so a retried call - and every following call
    in the same chat - waits it out instead of triggering another 429 (and
    another error log) straight away. Other chats are never delayed.
    """
    while True:
        remaining = _flood_until.get(chat_id, 0.0) - time.monotonic()
        if remaining <= 0:
            return
        logger.info(
            f"Telegram flood control: waiting {remaining:.1f}s before the next API call "
            f"in chat {chat_id}..."
        )
        await asyncio.sleep(remaining)


async def _await_send_pacing(chat_id: int) -> None:
    """Proactively space out our own outgoing messages for this chat (optional)."""
    interval = config.min_send_interval_sec
    if interval <= 0:
        return

    elapsed = time.monotonic() - _last_call_at.get(chat_id, 0.0)
    remaining = interval - elapsed
    if remaining > 0:
        logger.debug(f"Pacing API calls in chat {chat_id}: sleeping {remaining:.2f}s")
        await asyncio.sleep(remaining)


async def _call_api(
    chat_id: int,
    description: str,
    request: Callable[[], Awaitable],
    pace: bool = True,
):
    """Run a Telegram API call, honouring ``RetryAfter`` instead of dropping it.

    ``request`` must be a zero-argument callable returning a fresh coroutine, so
    every retry issues a real new request. Only HTTP 429 is retried: Telegram
    rejected that request outright, so re-issuing it can never duplicate a post.
    Other errors are raised unchanged, preserving the existing copy-before-delete
    guarantees.
    """
    attempts = max(1, config.flood_retry_max_attempts)
    last_error: Optional[Exception] = None

    for attempt in range(1, attempts + 1):
        await _await_flood_window(chat_id)
        if pace:
            await _await_send_pacing(chat_id)
            _last_call_at[chat_id] = time.monotonic()

        try:
            return await request()
        except RetryAfter as e:
            wait = _retry_after_seconds(e) + config.flood_retry_buffer_sec
            last_error = e

            # An extreme wait is not worth blocking the whole bot for: give up on this
            # call (the caller falls back) instead of registering the window.
            if wait > config.max_flood_wait_sec:
                logger.error(
                    f"{description} in chat {chat_id} was flood-limited for {wait:.0f}s, which "
                    f"exceeds MAX_FLOOD_WAIT_SEC={config.max_flood_wait_sec:.0f}: giving up "
                    f"(attempt {attempt}/{attempts})."
                )
                break

            # Remember the window so every following call in this chat waits as well.
            _flood_until[chat_id] = time.monotonic() + wait

            if attempt >= attempts:
                logger.error(
                    f"{description} in chat {chat_id} is still flood-limited after "
                    f"{attempt}/{attempts} attempt(s) (asked to wait {wait:.0f}s): {e}"
                )
                break

            logger.warning(
                f"Telegram flood control on {description} in chat {chat_id}: waiting "
                f"{wait:.0f}s before retrying (attempt {attempt + 1}/{attempts})"
            )
            await asyncio.sleep(wait)
        except Exception as e:  # non-flood errors keep the previous behaviour
            last_error = e
            break

    if last_error is not None:
        raise last_error
    raise RuntimeError(f"{description} failed in chat {chat_id} for an unknown reason")


async def _send_separator(
    chat_id: int,
    text: str,
    context: ContextTypes.DEFAULT_TYPE,
    message_thread_id: Optional[int] = None,
) -> bool:
    """Send a single separator line. Returns True only when it was delivered."""
    thread_kw = _thread_kwargs(message_thread_id)
    try:
        await _call_api(
            chat_id,
            "sending a separator",
            lambda: context.bot.send_message(chat_id=chat_id, text=text, **thread_kw),
        )
        return True
    except Exception as e:
        logger.error(f"Error sending separator in chat {chat_id}: {e}")
        return False


async def _delete_message(
    chat_id: int,
    message_id: int,
    context: ContextTypes.DEFAULT_TYPE,
) -> bool:
    """Delete a message, returning True only if Telegram confirmed the deletion."""
    try:
        await _call_api(
            chat_id,
            f"deleting message {message_id}",
            lambda: context.bot.delete_message(chat_id=chat_id, message_id=message_id),
        )
        return True
    except BadRequest as e:
        logger.warning(
            f"Cannot delete message {message_id} in chat {chat_id} ({e.message}). "
            "Ensure the bot is Admin with the 'Delete Messages' permission."
        )
        return False
    except Exception as e:
        logger.warning(f"Unexpected error deleting message {message_id} in chat {chat_id}: {e}")
        return False


async def _copy_message(
    chat_id: int,
    message_id: int,
    context: ContextTypes.DEFAULT_TYPE,
    message_thread_id: Optional[int] = None,
) -> Optional[int]:
    """Repost (copy) a message into the same chat (and topic), returning the new message ID.

    Telegram can only copy a message that still exists, so this MUST always be
    called *before* the source message is deleted.
    """
    thread_kw = _thread_kwargs(message_thread_id)
    try:
        copied = await _call_api(
            chat_id,
            f"reposting message {message_id}",
            lambda: context.bot.copy_message(
                chat_id=chat_id,
                from_chat_id=chat_id,
                message_id=message_id,
                **thread_kw,
            ),
        )
        return copied.message_id
    except Exception as e:
        logger.error(f"Could not repost message {message_id} in chat {chat_id}: {e}")
        return None


async def _copy_media_group(
    chat_id: int,
    message_ids: List[int],
    context: ContextTypes.DEFAULT_TYPE,
    message_thread_id: Optional[int] = None,
) -> List[int]:
    """Repost an album into the same chat (and topic), returning the created message IDs."""
    thread_kw = _thread_kwargs(message_thread_id)
    if hasattr(context.bot, "copy_messages"):
        try:
            copied = await _call_api(
                chat_id,
                f"reposting album {message_ids}",
                lambda: context.bot.copy_messages(
                    chat_id=chat_id,
                    from_chat_id=chat_id,
                    message_ids=message_ids,
                    **thread_kw,
                ),
            )
            return [item.message_id for item in copied]
        except Exception as e:
            logger.warning(
                f"Batch album repost failed in chat {chat_id} ({e}). "
                "Falling back to copying the album one message at a time."
            )

    copied_ids: List[int] = []
    for message_id in message_ids:
        new_id = await _copy_message(
            chat_id, message_id, context, message_thread_id=message_thread_id
        )
        if new_id is not None:
            copied_ids.append(new_id)
    return copied_ids


async def _can_delete_messages(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Check if the bot is allowed to delete other members' messages in this chat.

    The answer is cached per chat for ``PERMISSION_CACHE_TTL_SEC`` seconds so a
    burst of videos does not spend one ``get_chat_member`` call per video. Set the
    TTL to ``0`` to always ask Telegram.
    """
    ttl = config.permission_cache_ttl_sec
    if ttl > 0:
        cached = _permission_cache.get(chat_id)
        if cached is not None and cached[0] > time.monotonic():
            return cached[1]

    try:
        member = await _call_api(
            chat_id,
            "checking the bot's permissions",
            lambda: context.bot.get_chat_member(chat_id, context.bot.id),
            pace=False,
        )
    except Exception as e:
        logger.warning(f"Could not verify bot permissions in chat {chat_id}: {e}")
        return False

    if member.status == ChatMember.OWNER:
        can_delete = True
    elif member.status == ChatMember.ADMINISTRATOR:
        can_delete = bool(getattr(member, "can_delete_messages", False))
    else:
        can_delete = False

    if ttl > 0:
        _permission_cache[chat_id] = (time.monotonic() + ttl, can_delete)

    return can_delete


class MediaGroupCollector:
    """Buffers messages belonging to the same media group (album) and flushes them together."""

    def __init__(self):
        self._buffers: Dict[str, List[Message]] = {}
        self._tasks: Dict[str, asyncio.Task] = {}

    def add(
        self,
        media_group_id: str,
        message: Message,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        if media_group_id not in self._buffers:
            self._buffers[media_group_id] = []

        self._buffers[media_group_id].append(message)

        # Reset debounce timer
        if media_group_id in self._tasks and not self._tasks[media_group_id].done():
            self._tasks[media_group_id].cancel()

        self._tasks[media_group_id] = asyncio.create_task(
            self._flush_after_delay(media_group_id, message.chat.id, context)
        )

    async def _flush_after_delay(
        self,
        media_group_id: str,
        chat_id: int,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        try:
            await asyncio.sleep(config.media_group_debounce_sec)
        except asyncio.CancelledError:
            return

        messages = self._buffers.pop(media_group_id, [])
        self._tasks.pop(media_group_id, None)

        if not messages:
            return

        # Sort messages in chronological order
        messages.sort(key=lambda m: m.message_id)
        await process_media_group(chat_id, messages, context)


media_group_collector = MediaGroupCollector()


async def _send_converted_video(
    chat_id: int,
    message: Message,
    result: ConversionResult,
    filename: str,
    context: ContextTypes.DEFAULT_TYPE,
    message_thread_id: Optional[int] = None,
) -> Optional[int]:
    """Upload a converted MP4 video into the target chat/topic, returning message ID or ``None``."""
    is_standard_cloud_api = (not config.bot_api_local_mode) and (not config.bot_api_base_url)
    try:
        output_size = result.output_path.stat().st_size
    except OSError as e:
        logger.error(f"Converted MP4 file missing for message {message.message_id}: {e}")
        return None

    orig_video = getattr(message, "video", None)
    width = result.width or getattr(orig_video, "width", None)
    height = result.height or getattr(orig_video, "height", None)
    duration = result.duration or getattr(orig_video, "duration", None)
    caption = getattr(message, "caption", None)
    has_spoiler = bool(getattr(message, "has_spoiler", False))

    if is_standard_cloud_api and output_size > STANDARD_BOT_API_UPLOAD_LIMIT_BYTES:
        size_mb = output_size / (1024 * 1024)
        if is_mtproto_available():
            try:
                logger.info(
                    f"Uploading converted MP4 ({size_mb:.1f} MB) for message {message.message_id} "
                    f"via built-in MTProto (topic={message_thread_id})..."
                )
                return await upload_video_mtproto(
                    chat_id,
                    result.output_path,
                    filename=filename,
                    chat_username=getattr(getattr(message, "chat", None), "username", None),
                    message_thread_id=message_thread_id,
                    caption=caption,
                    width=width,
                    height=height,
                    duration=duration,
                    thumbnail_path=result.thumbnail_path,
                    has_spoiler=has_spoiler,
                )
            except Exception as e:
                logger.error(
                    f"MTProto upload failed for message {message.message_id} in chat {chat_id}: {e}"
                )
                return None

        _, mtproto_reason = get_mtproto_status()
        logger.warning(
            f"Converted MP4 for message {message.message_id} is {size_mb:.1f} MB, exceeding "
            f"Telegram's 50 MB standard Bot API upload limit. MTProto unavailable: {mtproto_reason}."
        )
        return None

    kwargs: Dict = {
        "chat_id": chat_id,
        "video": result.output_path,  # Path is retry-safe and zero-RAM in local_mode
        "filename": filename,
        "supports_streaming": True,
        **_thread_kwargs(message_thread_id),
    }
    if caption is not None:
        kwargs["caption"] = caption
    caption_entities = getattr(message, "caption_entities", None)
    if caption_entities:
        kwargs["caption_entities"] = caption_entities
    if has_spoiler:
        kwargs["has_spoiler"] = True
    if width:
        kwargs["width"] = width
    if height:
        kwargs["height"] = height
    if duration:
        kwargs["duration"] = duration
    if result.thumbnail_path is not None and result.thumbnail_path.is_file():
        kwargs["thumbnail"] = result.thumbnail_path

    try:
        sent = await _call_api(
            chat_id,
            f"uploading converted MP4 for message {message.message_id}",
            lambda: context.bot.send_video(**kwargs),
        )
        return sent.message_id
    except Exception as e:
        logger.error(f"Could not upload converted MP4 for message {message.message_id} in chat {chat_id}: {e}")
        return None


def _build_album_media_item(
    message: Message,
    converted: Dict[int, Tuple[ConversionResult, str]],
) -> InputMediaVideo:
    """Build an ``InputMediaVideo`` for either a converted MP4 or an existing MP4 video."""
    kwargs: Dict = {"supports_streaming": True}
    caption = getattr(message, "caption", None)
    if caption is not None:
        kwargs["caption"] = caption
    caption_entities = getattr(message, "caption_entities", None)
    if caption_entities:
        kwargs["caption_entities"] = caption_entities
    if getattr(message, "has_spoiler", False):
        kwargs["has_spoiler"] = True

    if message.message_id in converted:
        result, filename = converted[message.message_id]
        orig_video = getattr(message, "video", None)
        width = result.width or getattr(orig_video, "width", None)
        height = result.height or getattr(orig_video, "height", None)
        duration = result.duration or getattr(orig_video, "duration", None)
        if width:
            kwargs["width"] = width
        if height:
            kwargs["height"] = height
        if duration:
            kwargs["duration"] = duration
        if result.thumbnail_path is not None and result.thumbnail_path.is_file():
            kwargs["thumbnail"] = result.thumbnail_path
        kwargs["filename"] = filename
        return InputMediaVideo(media=result.output_path, **kwargs)

    return InputMediaVideo(media=message.video.file_id, **kwargs)


async def process_single_video(
    chat_id: int,
    message: Message,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Process a standalone video message.

    In "repost" mode the video ends up bracketed by separators:

        [top line] -> [reposted video] -> [bottom line]

    If the incoming video is not in MP4 format and conversion is enabled, it is
    remuxed to MP4 first (zero compression) and uploaded before the original is
    deleted. Forum topic ``message_thread_id`` is preserved for all messages.
    On any conversion or upload failure, the bot falls back cleanly to reposting
    the original message so no video is ever lost.
    """
    thread_id = get_message_thread_id(message)
    async with _get_chat_lock(chat_id, thread_id):
        top_line, bottom_line = get_active_separators_for_chat(chat_id)
        need_top_line = not is_last_separator(chat_id, thread_id)

        # "append" mode - or "repost" mode without the required admin right - keeps the
        # original video untouched and only closes it with a bottom line.
        if config.bot_mode != "repost" or not await _can_delete_messages(chat_id, context):
            delivered = await _send_separator(
                chat_id, bottom_line, context, message_thread_id=thread_id
            )
            set_last_separator(chat_id, delivered, thread_id)
            return

        should_convert = needs_mp4_conversion(message)
        extracted = extract_video_media(message)
        if extracted is not None:
            media_obj, media_kind = extracted
            logger.info(
                f"Processing {media_kind} msg={message.message_id} chat={chat_id} "
                f"topic={thread_id} name={getattr(media_obj, 'file_name', None)!r} "
                f"mime={getattr(media_obj, 'mime_type', None)!r} "
                f"size={getattr(media_obj, 'file_size', None)} convert={should_convert}"
            )

        # Convert non-MP4 videos before sending any separator so a conversion error
        # can seamlessly fall back to the standard copy_message flow.
        if should_convert:
            tmp_dir = Path(
                tempfile.mkdtemp(prefix="tg_mp4_", dir=config.conversion_temp_dir or None)
            )
            try:
                result, out_name = await prepare_mp4_for_message(context.bot, message, tmp_dir)

                if need_top_line:
                    await _send_separator(chat_id, top_line, context, message_thread_id=thread_id)

                sent_message_id = await _send_converted_video(
                    chat_id,
                    message,
                    result,
                    out_name,
                    context,
                    message_thread_id=thread_id,
                )

                if sent_message_id is None:
                    _last_conversion_status[chat_id] = (
                        f"⚠️ Converted {out_name} ({result.method}) but upload failed; "
                        "reposted original."
                    )
                    # Upload failed (e.g. >50 MB on standard API): fall back to reposting original.
                    copied_id = await _copy_message(
                        chat_id, message.message_id, context, message_thread_id=thread_id
                    )
                    if copied_id is not None:
                        if not await _delete_message(chat_id, message.message_id, context):
                            await _delete_message(chat_id, copied_id, context)
                else:
                    _last_conversion_status[chat_id] = (
                        f"✅ {out_name} ({result.method}, {result.elapsed_sec:.1f}s)"
                    )
                    if not await _delete_message(chat_id, message.message_id, context):
                        await _delete_message(chat_id, sent_message_id, context)

                delivered = await _send_separator(
                    chat_id, bottom_line, context, message_thread_id=thread_id
                )
                set_last_separator(chat_id, delivered, thread_id)
                return
            except FileTooLargeForApiError as e:
                _last_conversion_status[chat_id] = f"⚠️ Skipped: {e}"
                logger.warning(f"Skipping MP4 conversion for message {message.message_id}: {e}")
            except InsufficientDiskSpaceError as e:
                _last_conversion_status[chat_id] = f"❌ Disk space: {e}"
                logger.error(f"Skipping MP4 conversion for message {message.message_id}: {e}")
            except ConversionError as e:
                _last_conversion_status[chat_id] = f"❌ Failed: {e}"
                logger.warning(
                    f"MP4 conversion failed for message {message.message_id} in chat {chat_id}: {e}. "
                    "Falling back to reposting original."
                )
            except Exception as e:
                _last_conversion_status[chat_id] = f"❌ Error: {e}"
                logger.error(
                    f"Unexpected error converting message {message.message_id} in chat {chat_id}: {e}",
                    exc_info=True,
                )
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        # 1. Top separator first, so it lands above the reposted video.
        if need_top_line:
            await _send_separator(chat_id, top_line, context, message_thread_id=thread_id)

        # 2. Repost the video while the original message still exists.
        copied_message_id = await _copy_message(
            chat_id, message.message_id, context, message_thread_id=thread_id
        )

        if copied_message_id is None:
            # The video could not be reposted (e.g. protected content). Never delete the
            # original in that case: keep the video and fall back to appending a line.
            delivered = await _send_separator(
                chat_id, bottom_line, context, message_thread_id=thread_id
            )
            set_last_separator(chat_id, delivered, thread_id)
            return

        # 3. Remove the original only after the repost succeeded.
        if not await _delete_message(chat_id, message.message_id, context):
            # Deletion was refused after all: drop our own copy so the video is never
            # shown twice.
            await _delete_message(chat_id, copied_message_id, context)

        # 4. Bottom separator. A chat only counts as "closed" when a separator really
        #    landed last, so a flood-control failure cannot swallow the next video's
        #    top line.
        delivered = await _send_separator(
            chat_id, bottom_line, context, message_thread_id=thread_id
        )
        set_last_separator(chat_id, delivered, thread_id)


async def process_media_group(
    chat_id: int,
    messages: List[Message],
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Process an album of video messages grouped inside one separator pair.

    The album is reposted *before* the originals are deleted. Any non-MP4 items
    in the album are converted to MP4 first when conversion is enabled. Forum
    topic ``message_thread_id`` is preserved for all messages.
    """
    thread_id = next((t for t in (get_message_thread_id(m) for m in messages) if t is not None), None)
    thread_kw = _thread_kwargs(thread_id)

    async with _get_chat_lock(chat_id, thread_id):
        top_line, bottom_line = get_active_separators_for_chat(chat_id)
        need_top_line = not is_last_separator(chat_id, thread_id)
        message_ids = [m.message_id for m in messages]

        # "append" mode - or "repost" mode without the required admin right - keeps the
        # original album untouched and only closes it with a bottom line.
        if config.bot_mode != "repost" or not await _can_delete_messages(chat_id, context):
            delivered = await _send_separator(
                chat_id, bottom_line, context, message_thread_id=thread_id
            )
            set_last_separator(chat_id, delivered, thread_id)
            return

        # Convert non-MP4 items in the album when present.
        if any(needs_mp4_conversion(m) for m in messages):
            tmp_dir = Path(
                tempfile.mkdtemp(prefix="tg_mp4_album_", dir=config.conversion_temp_dir or None)
            )
            try:
                converted: Dict[int, Tuple[ConversionResult, str]] = {}
                for idx, msg in enumerate(messages):
                    if needs_mp4_conversion(msg):
                        item_dir = tmp_dir / f"item_{idx}"
                        item_dir.mkdir(parents=True, exist_ok=True)
                        converted[msg.message_id] = await prepare_mp4_for_message(
                            context.bot, msg, item_dir
                        )

                if need_top_line:
                    await _send_separator(chat_id, top_line, context, message_thread_id=thread_id)

                sent_ids: List[int] = []
                can_batch_video_album = (
                    hasattr(context.bot, "send_media_group")
                    and all(
                        m.message_id in converted
                        or (
                            getattr(m, "video", None) is not None
                            and getattr(m.video, "file_id", None) is not None
                        )
                        for m in messages
                    )
                )

                if can_batch_video_album:
                    try:
                        media_items = [_build_album_media_item(m, converted) for m in messages]
                        sent_messages = await _call_api(
                            chat_id,
                            f"uploading converted album {message_ids}",
                            lambda: context.bot.send_media_group(
                                chat_id=chat_id,
                                media=media_items,
                                **thread_kw,
                            ),
                        )
                        sent_ids = [item.message_id for item in sent_messages]
                    except Exception as e:
                        logger.warning(
                            f"Batch converted album upload failed in chat {chat_id} ({e}). "
                            "Falling back to sending items individually."
                        )
                        sent_ids = []

                if not sent_ids:
                    for msg in messages:
                        if msg.message_id in converted:
                            result, out_name = converted[msg.message_id]
                            new_id = await _send_converted_video(
                                chat_id,
                                msg,
                                result,
                                out_name,
                                context,
                                message_thread_id=thread_id,
                            )
                        else:
                            new_id = await _copy_message(
                                chat_id, msg.message_id, context, message_thread_id=thread_id
                            )
                        if new_id is not None:
                            sent_ids.append(new_id)

                if len(sent_ids) == len(message_ids):
                    _last_conversion_status[chat_id] = (
                        f"✅ Converted {len(converted)} album video(s) to MP4"
                    )
                    all_deleted = True
                    for message_id in message_ids:
                        if not await _delete_message(chat_id, message_id, context):
                            all_deleted = False
                    if not all_deleted:
                        for sent_id in sent_ids:
                            await _delete_message(chat_id, sent_id, context)
                else:
                    _last_conversion_status[chat_id] = (
                        f"⚠️ Converted album upload incomplete ({len(sent_ids)}/{len(message_ids)})."
                    )
                    logger.warning(
                        f"Converted album repost in chat {chat_id} incomplete "
                        f"({len(sent_ids)}/{len(message_ids)} items sent). Keeping the originals."
                    )
                    for sent_id in sent_ids:
                        await _delete_message(chat_id, sent_id, context)

                delivered = await _send_separator(
                    chat_id, bottom_line, context, message_thread_id=thread_id
                )
                set_last_separator(chat_id, delivered, thread_id)
                return
            except (FileTooLargeForApiError, InsufficientDiskSpaceError, ConversionError) as e:
                _last_conversion_status[chat_id] = f"⚠️ Album skipped: {e}"
                logger.warning(
                    f"Album MP4 conversion failed in chat {chat_id}: {e}. "
                    "Falling back to reposting original album."
                )
            except Exception as e:
                _last_conversion_status[chat_id] = f"❌ Album error: {e}"
                logger.error(
                    f"Unexpected error converting album in chat {chat_id}: {e}",
                    exc_info=True,
                )
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        # 1. Top separator first, so it lands above the reposted album.
        if need_top_line:
            await _send_separator(chat_id, top_line, context, message_thread_id=thread_id)

        # 2. Repost the album while the original messages still exist.
        copied_ids = await _copy_media_group(
            chat_id, message_ids, context, message_thread_id=thread_id
        )

        if len(copied_ids) == len(message_ids):
            # 3. Delete the originals only when every album item was reposted.
            all_deleted = True
            for message_id in message_ids:
                if not await _delete_message(chat_id, message_id, context):
                    all_deleted = False

            if not all_deleted:
                # Roll the reposted album back so nothing is duplicated.
                for copied_id in copied_ids:
                    await _delete_message(chat_id, copied_id, context)
        else:
            # An incomplete repost would silently drop videos from the album, so keep
            # the original album and remove the partial copies instead.
            logger.warning(
                f"Album repost in chat {chat_id} incomplete "
                f"({len(copied_ids)}/{len(message_ids)} items copied). Keeping the originals."
            )
            for copied_id in copied_ids:
                await _delete_message(chat_id, copied_id, context)

        # 4. Bottom separator. A chat only counts as "closed" when a separator really
        #    landed last, so a flood-control failure cannot swallow the next album's
        #    top line.
        delivered = await _send_separator(
            chat_id, bottom_line, context, message_thread_id=thread_id
        )
        set_last_separator(chat_id, delivered, thread_id)


# ==============================================================================
# Telegram Handlers
# ==============================================================================

async def handle_incoming_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Main message handler. Detects videos and separates them."""
    message = update.effective_message
    if not message or not message.chat:
        return

    chat_id = message.chat.id

    # Ignore messages from the bot itself to prevent recursion
    if message.from_user and message.from_user.id == context.bot.id:
        return

    # Whitelist check
    if not is_chat_allowed(chat_id):
        return

    # If it is NOT a video post, clear the separator state for this topic/chat
    if not is_video_message(message):
        # A normal message arrived, so future videos in this topic will need a top separator
        set_last_separator(chat_id, False, get_message_thread_id(message))
        return

    # If it has a media group ID (album):
    if message.media_group_id:
        media_group_collector.add(message.media_group_id, message, context)
        return

    # Standalone video
    await process_single_video(chat_id, message, context)


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for /start command."""
    user = update.effective_user
    chat = update.effective_chat
    top_line, bottom_line = get_active_separators_for_chat(chat.id)

    welcome_text = (
        f"👋 <b>Welcome to Video Line Separator Bot</b>, {user.first_name if user else 'Friend'}!\n\n"
        "✨ I automatically add clean, premium line separators above and below videos "
        "uploaded or forwarded to your group.\n\n"
        "<b>Current Configuration:</b>\n"
        f"• Mode: <code>{config.bot_mode}</code>\n"
        f"• Active Style: <code>{get_chat_style(chat.id)}</code>\n\n"
        "<b>Style Preview:</b>\n"
        f"<code>{top_line}</code>\n"
        "🎬 <i>[Your Video Here]</i>\n"
        f"<code>{bottom_line}</code>\n\n"
        "<b>How to use:</b>\n"
        "1. Add me to your Telegram Group.\n"
        "2. Promote me to <b>Administrator</b> with <b>Delete Messages</b> & <b>Send Messages</b> permissions.\n"
        "3. Send or forward any video to the group!\n\n"
        "Type /help to see all available commands and styles."
    )
    await update.effective_message.reply_text(welcome_text, parse_mode=ParseMode.HTML)


async def handle_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for /help command."""
    help_text = (
        "📖 <b>Video Line Separator Bot - Commands & Help</b>\n\n"
        "<b>Available Commands:</b>\n"
        "• /start - Welcome & quick overview\n"
        "• /help - Display this guide\n"
        "• /style - Preview all available line styles\n"
        "• /style &lt;name&gt; - Change line style for this chat (Admins only)\n"
        "• /status - Check bot permissions and health\n"
        "• /update - Pull latest code from GitHub & restart bot (Owner only)\n\n"
        "<b>Preset Styles:</b>\n"
        "• <code>luxury_gold</code>\n"
        "• <code>minimal_sleek</code>\n"
        "• <code>diamond_dots</code>\n"
        "• <code>modern_bar</code>\n"
        "• <code>aesthetic_stars</code>\n"
        "• <code>glowing_neon</code>\n"
        "• <code>clean_double</code>\n"
        "• <code>tribal_flair</code>\n"
        "• <code>custom</code> (configured via .env)\n\n"
        "💡 <i>Tip: For seamless top & bottom separation, make sure the bot has "
        "<b>Delete Messages</b> permission in your group!</i>"
    )
    await update.effective_message.reply_text(help_text, parse_mode=ParseMode.HTML)


async def handle_style(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for /style command. Previews or sets the separator style."""
    chat = update.effective_chat
    user = update.effective_user
    args = context.args

    presets = get_available_styles()

    # If no argument, show all available styles with live previews
    if not args:
        current_style = get_chat_style(chat.id)
        lines = [
            f"🎨 <b>Line Separator Styles</b> (Current: <code>{current_style}</code>)\n"
            "To switch style, send: <code>/style &lt;style_name&gt;</code>\n"
        ]

        for name, (top, _) in presets.items():
            active_marker = " ✅" if name == current_style else ""
            lines.append(f"• <b>{name}</b>{active_marker}:\n<code>{top}</code>\n")

        lines.append("• <b>custom</b>:\nDefined via <code>CUSTOM_SEPARATOR_TOP</code> in <code>.env</code>")
        await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
        return

    # Changing the style:
    chosen_style = args[0].strip().lower()

    # Check permission in group chats
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        if not await is_user_admin(chat.id, user.id, context):
            await update.effective_message.reply_text(
                "⚠️ Only group administrators can change the separator style.",
                parse_mode=ParseMode.HTML,
            )
            return

    if chosen_style not in presets and chosen_style != "custom":
        valid_names = ", ".join(f"<code>{s}</code>" for s in list(presets.keys()) + ["custom"])
        await update.effective_message.reply_text(
            f"❌ Unknown style <code>{chosen_style}</code>.\n\nValid choices are: {valid_names}",
            parse_mode=ParseMode.HTML,
        )
        return

    set_chat_style(chat.id, chosen_style)
    top_line, bottom_line = get_active_separators_for_chat(chat.id)

    response = (
        f"✅ <b>Separator style updated to:</b> <code>{chosen_style}</code>\n\n"
        "<b>Preview:</b>\n"
        f"<code>{top_line}</code>\n"
        "🎬 <i>[Video Post]</i>\n"
        f"<code>{bottom_line}</code>"
    )
    await update.effective_message.reply_text(response, parse_mode=ParseMode.HTML)


async def handle_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for /status command. Verifies bot permissions and operational status."""
    chat = update.effective_chat
    bot_member = None
    can_delete = False

    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        try:
            bot_member = await context.bot.get_chat_member(chat.id, context.bot.id)
            if bot_member.status in (ChatMember.ADMINISTRATOR, ChatMember.OWNER):
                can_delete = bool(getattr(bot_member, "can_delete_messages", False))
        except Exception as e:
            logger.warning(f"Error fetching bot member info: {e}")

    mode = config.bot_mode
    style = get_chat_style(chat.id)
    top, bottom = get_active_separators_for_chat(chat.id)

    mtproto_ok, mtproto_reason = get_mtproto_status()
    if config.bot_api_local_mode:
        large_file_mode = "✅ Local Bot API (up to 2 GB)"
    elif mtproto_ok:
        large_file_mode = "✅ Built-in MTProto / Telethon (up to 2 GB)"
    else:
        large_file_mode = f"⚠️ Standard API (20 MB limit — {html.escape(mtproto_reason)})"

    thread_id = get_message_thread_id(update.effective_message)
    status_lines = [
        "🤖 <b>Bot Status & Diagnostic Report</b>\n",
        f"• <b>Status:</b> 🟢 Running",
        f"• <b>Chat ID:</b> <code>{chat.id}</code>",
        f"• <b>Chat Type:</b> <code>{chat.type}</code>",
    ]
    if thread_id is not None:
        status_lines.append(f"• <b>Topic Thread ID:</b> <code>{thread_id}</code>")
    status_lines.extend([
        f"• <b>Mode:</b> <code>{mode}</code>",
        f"• <b>Current Style:</b> <code>{style}</code>",
        f"• <b>MP4 Auto-Convert:</b> {'✅ Enabled' if config.convert_non_mp4_to_mp4 else '❌ Disabled'}",
        f"• <b>FFmpeg:</b> {'✅ Available' if is_ffmpeg_available() else '❌ Missing (run: sudo apt install -y ffmpeg)'}",
        f"• <b>Large File Mode (2 GB):</b> {large_file_mode}",
    ])
    last_conv = _last_conversion_status.get(chat.id)
    if last_conv:
        status_lines.append(f"• <b>Last Conversion:</b> {html.escape(last_conv)}")

    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        is_admin = bot_member and bot_member.status in (ChatMember.ADMINISTRATOR, ChatMember.OWNER)
        status_lines.append(f"• <b>Is Bot Admin:</b> {'✅ Yes' if is_admin else '❌ No'}")
        status_lines.append(f"• <b>Can Delete Messages:</b> {'✅ Yes' if can_delete else '❌ No'}")

        if mode == "repost" and not can_delete:
            status_lines.append(
                "\n⚠️ <b>Warning:</b> Bot is in <code>repost</code> mode but does NOT have "
                "<b>Delete Messages</b> permission. It will fallback to append mode until permission is granted."
            )
    else:
        status_lines.append("• <i>(Private chat mode)</i>")

    status_lines.append(f"\n<b>Style Preview:</b>\n<code>{top}</code>\n🎬 <i>[Video]</i>\n<code>{bottom}</code>")

    await update.effective_message.reply_text("\n".join(status_lines), parse_mode=ParseMode.HTML)


async def handle_update(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for /update command. Pulls latest git code, updates pip, and restarts service."""
    user = update.effective_user
    chat = update.effective_chat
    if not user:
        return

    # Check authorization
    is_owner = (config.owner_id is not None and user.id == config.owner_id)
    is_admin_user = (user.id in config.admin_user_ids)

    # If OWNER_ID is not configured, allow group owner if in group
    is_group_owner = False
    if config.owner_id is None and not config.admin_user_ids:
        if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
            try:
                member = await context.bot.get_chat_member(chat.id, user.id)
                is_group_owner = (member.status == ChatMember.OWNER)
            except Exception:
                is_group_owner = False

    if not (is_owner or is_admin_user or is_group_owner):
        warning_msg = (
            "⛔ <b>Access Denied:</b> You are not authorized to update the bot.\n\n"
            f"Your Telegram User ID is: <code>{user.id}</code>\n"
            "To authorize yourself, set <code>OWNER_ID=" f"{user.id}</code> in your <code>.env</code> file."
        )
        await update.effective_message.reply_text(warning_msg, parse_mode=ParseMode.HTML)
        return

    status_msg = await update.effective_message.reply_text(
        "⏳ <b>Initiating bot update...</b>\nPulling latest code from GitHub repository...",
        parse_mode=ParseMode.HTML,
    )

    try:
        # 1. Git pull / fetch & reset
        proc = await asyncio.create_subprocess_shell(
            "git fetch origin && git reset --hard origin/$(git branch --show-current || echo main)",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()

        # 2. Get latest commit info
        log_proc = await asyncio.create_subprocess_shell(
            "git log -1 --pretty=format:'%h - %s (%an, %ar)'",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        log_out, _ = await log_proc.communicate()
        latest_commit = log_out.decode().strip() or "Latest version"

        # 3. Update pip dependencies inside the active interpreter's venv (+ optional cryptg speedup)
        pip_proc = await asyncio.create_subprocess_shell(
            f'"{sys.executable}" -m pip install -r requirements.txt --quiet',
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await pip_proc.communicate()
        cryptg_proc = await asyncio.create_subprocess_shell(
            f'"{sys.executable}" -m pip install cryptg --quiet || true',
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await cryptg_proc.communicate()

        # 4. Ensure ffmpeg is installed for MP4 conversion (non-fatal if no apt/sudo)
        if not is_ffmpeg_available():
            try:
                ff_proc = await asyncio.create_subprocess_shell(
                    "if command -v apt-get >/dev/null 2>&1; then "
                    "sudo -n apt-get update -y && sudo -n apt-get install -y ffmpeg; "
                    "fi",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                await ff_proc.communicate()
            except Exception:
                pass

        ffmpeg_state = "✅ Available" if is_ffmpeg_available() else "❌ Missing (run: sudo apt install -y ffmpeg)"
        await status_msg.edit_text(
            f"✅ <b>Update Successful!</b>\n\n"
            f"📦 <b>Commit:</b> <code>{latest_commit}</code>\n"
            f"🎞️ <b>FFmpeg:</b> {ffmpeg_state}\n\n"
            "♻️ <b>Restarting bot service...</b> Please wait a few moments for the new version to become active.",
            parse_mode=ParseMode.HTML,
        )

        # Trigger restart
        await asyncio.sleep(1)
        try:
            await asyncio.create_subprocess_shell("sudo systemctl restart line-separator-bot")
        except Exception:
            pass

        sys.exit(0)

    except Exception as e:
        logger.error(f"Error during bot update: {e}", exc_info=True)
        await status_msg.edit_text(
            f"❌ <b>Update Failed:</b>\n<code>{str(e)}</code>",
            parse_mode=ParseMode.HTML,
        )

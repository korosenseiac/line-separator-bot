"""Configuration module for Telegram Video Line Separator Bot."""

import os
from dataclasses import dataclass, field
from typing import List, Optional, Set

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def _str_to_bool(val: str, default: bool = False) -> bool:
    if val is None:
        return default
    val_clean = val.strip().lower()
    if val_clean in ("true", "1", "yes", "on", "t"):
        return True
    if val_clean in ("false", "0", "no", "off", "f"):
        return False
    return default


def _parse_chat_ids(val: str) -> Set[int]:
    if not val or not val.strip():
        return set()
    result = set()
    for item in val.split(","):
        cleaned = item.strip()
        if cleaned:
            try:
                result.add(int(cleaned))
            except ValueError:
                pass
    return result


def _strip_quotes(val: Optional[str]) -> str:
    """Strip whitespace and matching outer single or double quotes."""
    cleaned = (val or "").strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def _parse_int(val: Optional[str], default: int, minimum: int = 1) -> int:
    """Parse an integer env var, falling back to ``default`` and clamping to ``minimum``."""
    try:
        parsed = int((val or "").strip())
    except (TypeError, ValueError):
        return default
    return max(minimum, parsed)


def _parse_float(val: Optional[str], default: float, minimum: float = 0.0) -> float:
    """Parse a float env var, falling back to ``default`` and clamping to ``minimum``."""
    try:
        parsed = float((val or "").strip())
    except (TypeError, ValueError):
        return default
    return max(minimum, parsed)


@dataclass
class BotConfig:
    bot_token: str
    bot_mode: str = "repost"  # "repost" or "append"
    separator_style: str = "luxury_gold"
    custom_separator_top: str = "━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    custom_separator_bottom: str = "━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    allowed_chat_ids: Set[int] = field(default_factory=set)
    owner_id: Optional[int] = None
    admin_user_ids: Set[int] = field(default_factory=set)
    include_animations: bool = True
    include_video_documents: bool = True
    include_video_notes: bool = True
    media_group_debounce_sec: float = 1.2
    flood_retry_max_attempts: int = 5
    flood_retry_buffer_sec: float = 1.0
    max_flood_wait_sec: float = 120.0
    permission_cache_ttl_sec: float = 300.0
    min_send_interval_sec: float = 0.0
    convert_non_mp4_to_mp4: bool = True
    convert_forwarded_only: bool = False
    conversion_allow_reencode: bool = True
    conversion_max_concurrent: int = 1
    conversion_ffmpeg_threads: int = 2
    conversion_timeout_sec: float = 600.0
    conversion_temp_dir: str = ""
    conversion_min_free_mb: int = 512
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    bot_api_base_url: str = ""
    bot_api_file_url: str = ""
    bot_api_local_mode: bool = False
    telegram_media_timeout_sec: float = 600.0
    telegram_api_id: Optional[int] = None
    telegram_api_hash: str = ""
    mtproto_session_path: str = "bot_mtproto"
    log_level: str = "INFO"

    @classmethod
    def load_from_env(cls) -> "BotConfig":
        token = _strip_quotes(os.getenv("BOT_TOKEN", ""))
        mode = os.getenv("BOT_MODE", "repost").strip().lower()
        if mode not in ("repost", "append"):
            mode = "repost"

        style = os.getenv("SEPARATOR_STYLE", "luxury_gold").strip().lower()
        custom_top = os.getenv("CUSTOM_SEPARATOR_TOP", "━━━━━━━━━━━━━━━━━━━━━━━━━━━━").strip()
        custom_bottom = os.getenv("CUSTOM_SEPARATOR_BOTTOM", "━━━━━━━━━━━━━━━━━━━━━━━━━━━━").strip()
        allowed_ids_raw = os.getenv("ALLOWED_CHAT_IDS", "")
        allowed_chat_ids = _parse_chat_ids(allowed_ids_raw)

        owner_raw = os.getenv("OWNER_ID", "").strip()
        owner_id = int(owner_raw) if owner_raw.isdigit() or (owner_raw.startswith("-") and owner_raw[1:].isdigit()) else None

        admin_ids_raw = os.getenv("ADMIN_USER_IDS", "")
        admin_user_ids = _parse_chat_ids(admin_ids_raw)

        include_animations = _str_to_bool(os.getenv("INCLUDE_ANIMATIONS"), default=True)
        include_video_docs = _str_to_bool(os.getenv("INCLUDE_VIDEO_DOCUMENTS"), default=True)
        include_video_notes = _str_to_bool(os.getenv("INCLUDE_VIDEO_NOTES"), default=True)

        try:
            debounce_sec = float(os.getenv("MEDIA_GROUP_DEBOUNCE_SEC", "1.2").strip())
        except ValueError:
            debounce_sec = 1.2

        # Flood control (HTTP 429 / RetryAfter) handling
        flood_retry_max_attempts = _parse_int(os.getenv("FLOOD_RETRY_MAX_ATTEMPTS"), 5, minimum=1)
        flood_retry_buffer_sec = _parse_float(os.getenv("FLOOD_RETRY_BUFFER_SEC"), 1.0, minimum=0.0)
        max_flood_wait_sec = _parse_float(os.getenv("MAX_FLOOD_WAIT_SEC"), 120.0, minimum=0.0)
        permission_cache_ttl_sec = _parse_float(os.getenv("PERMISSION_CACHE_TTL_SEC"), 300.0, minimum=0.0)
        min_send_interval_sec = _parse_float(os.getenv("MIN_SEND_INTERVAL_SEC"), 0.0, minimum=0.0)

        # Non-MP4 to MP4 conversion settings (fast, lossless remuxing for low-RAM VPS)
        convert_non_mp4_to_mp4 = _str_to_bool(os.getenv("CONVERT_NON_MP4_TO_MP4"), default=True)
        convert_forwarded_only = _str_to_bool(os.getenv("CONVERT_FORWARDED_ONLY"), default=False)
        conversion_allow_reencode = _str_to_bool(os.getenv("CONVERSION_ALLOW_REENCODE"), default=True)
        conversion_max_concurrent = _parse_int(os.getenv("CONVERSION_MAX_CONCURRENT"), 1, minimum=1)
        conversion_ffmpeg_threads = _parse_int(os.getenv("CONVERSION_FFMPEG_THREADS"), 2, minimum=1)
        conversion_timeout_sec = _parse_float(os.getenv("CONVERSION_TIMEOUT_SEC"), 600.0, minimum=10.0)
        conversion_temp_dir = os.getenv("CONVERSION_TEMP_DIR", "").strip()
        conversion_min_free_mb = _parse_int(os.getenv("CONVERSION_MIN_FREE_MB"), 512, minimum=0)
        ffmpeg_path = os.getenv("FFMPEG_PATH", "ffmpeg").strip() or "ffmpeg"
        ffprobe_path = os.getenv("FFPROBE_PATH", "ffprobe").strip() or "ffprobe"

        # Optional Local Telegram Bot API server settings (enables 2 GB zero-RAM transfers)
        bot_api_base_url = os.getenv("BOT_API_BASE_URL", "").strip()
        bot_api_file_url = os.getenv("BOT_API_FILE_URL", "").strip()
        bot_api_local_mode = _str_to_bool(os.getenv("BOT_API_LOCAL_MODE"), default=False)
        telegram_media_timeout_sec = _parse_float(
            os.getenv("TELEGRAM_MEDIA_TIMEOUT_SEC"), 600.0, minimum=10.0
        )

        # Optional built-in MTProto (Telethon) settings for 2 GB transfers without Docker
        api_id_raw = _strip_quotes(os.getenv("TELEGRAM_API_ID", ""))
        telegram_api_id = int(api_id_raw) if api_id_raw.isdigit() and int(api_id_raw) > 0 else None
        telegram_api_hash = _strip_quotes(os.getenv("TELEGRAM_API_HASH", ""))
        mtproto_session_path = _strip_quotes(os.getenv("MTPROTO_SESSION_PATH", "bot_mtproto")) or "bot_mtproto"

        log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper()

        return cls(
            bot_token=token,
            bot_mode=mode,
            separator_style=style,
            custom_separator_top=custom_top,
            custom_separator_bottom=custom_bottom,
            allowed_chat_ids=allowed_chat_ids,
            owner_id=owner_id,
            admin_user_ids=admin_user_ids,
            include_animations=include_animations,
            include_video_documents=include_video_docs,
            include_video_notes=include_video_notes,
            media_group_debounce_sec=debounce_sec,
            flood_retry_max_attempts=flood_retry_max_attempts,
            flood_retry_buffer_sec=flood_retry_buffer_sec,
            max_flood_wait_sec=max_flood_wait_sec,
            permission_cache_ttl_sec=permission_cache_ttl_sec,
            min_send_interval_sec=min_send_interval_sec,
            convert_non_mp4_to_mp4=convert_non_mp4_to_mp4,
            convert_forwarded_only=convert_forwarded_only,
            conversion_allow_reencode=conversion_allow_reencode,
            conversion_max_concurrent=conversion_max_concurrent,
            conversion_ffmpeg_threads=conversion_ffmpeg_threads,
            conversion_timeout_sec=conversion_timeout_sec,
            conversion_temp_dir=conversion_temp_dir,
            conversion_min_free_mb=conversion_min_free_mb,
            ffmpeg_path=ffmpeg_path,
            ffprobe_path=ffprobe_path,
            bot_api_base_url=bot_api_base_url,
            bot_api_file_url=bot_api_file_url,
            bot_api_local_mode=bot_api_local_mode,
            telegram_media_timeout_sec=telegram_media_timeout_sec,
            telegram_api_id=telegram_api_id,
            telegram_api_hash=telegram_api_hash,
            mtproto_session_path=mtproto_session_path,
            log_level=log_level,
        )


# Global config instance loaded at module import time
config = BotConfig.load_from_env()

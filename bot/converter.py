"""Fast, lightweight, zero-compression non-MP4 to MP4 converter for low-RAM VPS.

Primary strategy is lossless container remuxing (``ffmpeg -c copy``), which
converts even 2 GB videos in seconds using ~15-30 MB RAM and zero re-encoding.
When the audio codec is incompatible with MP4 (e.g. Opus, Vorbis, AC3, PCM),
only the audio stream is transcoded to AAC while the video stream is still
copied losslessly. A lightweight ``libx264 -preset ultrafast`` fallback is used
only as a last resort when the video codec itself cannot be muxed into MP4
(e.g. VP8, WMV3, FLV1) and ``CONVERSION_ALLOW_REENCODE=true``.
"""

import asyncio
import json
import logging
import os
import shutil
import time
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Tuple

try:
    import httpx
except ImportError:  # pragma: no cover - httpx ships with python-telegram-bot
    httpx = None  # type: ignore[assignment]

try:
    from telegram.error import BadRequest
except ImportError:  # pragma: no cover - allows importing without python-telegram-bot
    BadRequest = Exception  # type: ignore[assignment,misc]

from bot.config import config
from bot.mtproto import download_message_media_mtproto, get_mtproto_status, is_mtproto_available

logger = logging.getLogger(__name__)

VIDEO_EXTENSIONS: Tuple[str, ...] = (
    ".mp4",
    ".mkv",
    ".mov",
    ".avi",
    ".webm",
    ".flv",
    ".wmv",
    ".m4v",
    ".3gp",
    ".ts",
    ".mts",
    ".m2ts",
    ".mpg",
    ".mpeg",
    ".ogv",
    ".vob",
)

MP4_COPY_VIDEO_CODECS = frozenset({"h264", "hevc", "mpeg4", "vp9", "av1", "mpeg2video"})
MP4_COPY_AUDIO_CODECS = frozenset({"aac", "mp3"})

STANDARD_BOT_API_DOWNLOAD_LIMIT_BYTES = 20 * 1024 * 1024  # 20 MB
STANDARD_BOT_API_UPLOAD_LIMIT_BYTES = 50 * 1024 * 1024  # 50 MB
_STREAM_CHUNK_BYTES = 1024 * 1024  # 1 MB streaming chunks (keeps RAM flat)

# Event-loop-scoped semaphores: loop -> (limit, asyncio.Semaphore)
_loop_semaphores: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Tuple[int, asyncio.Semaphore]]" = (
    weakref.WeakKeyDictionary()
)


class ConversionError(Exception):
    """Base error raised when converting or preparing a video fails."""


class FileTooLargeForApiError(ConversionError):
    """Raised when a file exceeds the standard Telegram Bot API download limit."""


class InsufficientDiskSpaceError(ConversionError):
    """Raised when free disk space is below the safety threshold."""


@dataclass
class VideoProbeInfo:
    """Lightweight media metadata returned by ``ffprobe``."""

    video_codec: Optional[str] = None
    audio_codec: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    duration: Optional[int] = None


@dataclass
class ConversionResult:
    """Output artifact and metadata from ``convert_to_mp4``."""

    output_path: Path
    method: str
    elapsed_sec: float
    width: Optional[int] = None
    height: Optional[int] = None
    duration: Optional[int] = None
    thumbnail_path: Optional[Path] = None


def _get_conversion_semaphore() -> asyncio.Semaphore:
    """Return a concurrency semaphore bound to the current running event loop."""
    loop = asyncio.get_running_loop()
    limit = max(1, config.conversion_max_concurrent)
    entry = _loop_semaphores.get(loop)
    if entry is None or entry[0] != limit:
        sem = asyncio.Semaphore(limit)
        _loop_semaphores[loop] = (limit, sem)
        return sem
    return entry[1]


def is_ffmpeg_available() -> bool:
    """Return True if the configured ``ffmpeg`` binary is reachable on PATH or filesystem."""
    binary = config.ffmpeg_path or "ffmpeg"
    return shutil.which(binary) is not None or os.path.isfile(binary)


def is_ffprobe_available() -> bool:
    """Return True if the configured ``ffprobe`` binary is reachable on PATH or filesystem."""
    binary = config.ffprobe_path or "ffprobe"
    return shutil.which(binary) is not None or os.path.isfile(binary)


def is_forwarded_message(message: Any) -> bool:
    """Return True if the Telegram message is a forwarded message."""
    if not message:
        return False
    return (
        getattr(message, "forward_origin", None) is not None
        or getattr(message, "forward_date", None) is not None
    )


def extract_video_media(message: Any) -> Optional[Tuple[Any, str]]:
    """Return ``(media_obj, kind)`` for convertible video messages, else ``None``.

    ``video_note`` (round bubble) and ``animation`` (GIF/loop) are intentionally
    excluded so their native Telegram behaviour is preserved.
    """
    if not message:
        return None

    video = getattr(message, "video", None)
    if video is not None:
        return video, "video"

    if config.include_video_documents:
        doc = getattr(message, "document", None)
        if doc is not None:
            mime = (getattr(doc, "mime_type", None) or "").strip().lower()
            file_name = (getattr(doc, "file_name", None) or "").strip().lower()
            if mime.startswith("video/") or any(file_name.endswith(ext) for ext in VIDEO_EXTENSIONS):
                return doc, "document"

    return None


def needs_mp4_conversion(message: Any) -> bool:
    """Return True when ``message`` carries a non-MP4 video that should be converted."""
    if not message or not config.convert_non_mp4_to_mp4:
        return False

    if config.convert_forwarded_only and not is_forwarded_message(message):
        return False

    extracted = extract_video_media(message)
    if extracted is None:
        return False

    media, kind = extracted
    mime = (getattr(media, "mime_type", None) or "").strip().lower()
    file_name = (getattr(media, "file_name", None) or "").strip().lower()
    ext = Path(file_name).suffix if file_name else ""

    if ext and ext != ".mp4":
        return True

    if mime.startswith("video/") and mime != "video/mp4":
        return True

    if kind == "document":
        if ext == ".mp4" or mime == "video/mp4":
            return False
        return True

    # Native message.video with .mp4, video/mp4, or unset mime/file_name is already MP4.
    return False


def build_mp4_filename(original_name: Optional[str], fallback_stem: str = "video") -> str:
    """Return a clean ``.mp4`` filename derived from ``original_name``."""
    if original_name:
        cleaned = os.path.basename(original_name.replace("\\", "/")).strip()
        stem = Path(cleaned).stem.strip()
        if stem:
            return f"{stem}.mp4"
    return f"{fallback_stem}.mp4"


def check_disk_space(target_dir: Path, required_bytes: int) -> None:
    """Ensure ``target_dir`` has enough free space before writing large files."""
    min_floor = max(0, config.conversion_min_free_mb) * 1024 * 1024
    min_required = max(max(0, required_bytes), min_floor)
    if min_required <= 0:
        return

    free = shutil.disk_usage(target_dir).free
    if free < min_required:
        free_mb = free / (1024 * 1024)
        req_mb = min_required / (1024 * 1024)
        raise InsufficientDiskSpaceError(
            f"Insufficient free disk space in {target_dir}: "
            f"{free_mb:.1f} MB available, {req_mb:.1f} MB required."
        )


async def _run_subprocess(cmd: List[str], timeout_sec: float) -> Tuple[int, bytes, bytes]:
    """Run an external binary without blocking the event loop, killing on timeout."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        raise ConversionError(f"Command timed out after {timeout_sec:.0f}s: {cmd[0]}")
    return proc.returncode or 0, stdout, stderr


async def _run_ffmpeg(cmd: List[str], timeout_sec: float) -> Tuple[int, str]:
    """Run ``ffmpeg`` with stdout discarded and stderr captured (only errors)."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        raise ConversionError(f"FFmpeg timed out after {timeout_sec:.0f}s")
    return proc.returncode or 0, stderr.decode("utf-8", errors="replace").strip()


async def probe_video(input_path: Path, timeout_sec: float = 30.0) -> Optional[VideoProbeInfo]:
    """Inspect codecs and dimensions with ``ffprobe`` (~20-50 ms, ~5 MB RAM)."""
    if not is_ffprobe_available():
        return None

    ffprobe_bin = config.ffprobe_path or "ffprobe"
    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name,width,height:format=duration",
        "-of",
        "json",
        str(input_path),
    ]
    try:
        code, stdout, _ = await _run_subprocess(cmd, timeout_sec=timeout_sec)
        if code != 0 or not stdout:
            return None
        payload = json.loads(stdout.decode("utf-8", errors="replace"))
    except Exception as e:
        logger.debug(f"ffprobe failed for {input_path}: {e}")
        return None

    video_codec: Optional[str] = None
    audio_codec: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None

    for stream in payload.get("streams", []):
        codec_type = (stream.get("codec_type") or "").lower()
        codec_name = (stream.get("codec_name") or "").lower() or None
        if codec_type == "video" and video_codec is None:
            video_codec = codec_name
            try:
                width = int(stream["width"]) if stream.get("width") else None
                height = int(stream["height"]) if stream.get("height") else None
            except (TypeError, ValueError):
                width = height = None
        elif codec_type == "audio" and audio_codec is None:
            audio_codec = codec_name

    duration: Optional[int] = None
    raw_duration = (payload.get("format") or {}).get("duration")
    if raw_duration is not None:
        try:
            parsed_dur = float(raw_duration)
            if parsed_dur > 0:
                duration = max(1, int(round(parsed_dur)))
        except (TypeError, ValueError):
            duration = None

    return VideoProbeInfo(
        video_codec=video_codec,
        audio_codec=audio_codec,
        width=width,
        height=height,
        duration=duration,
    )


async def extract_thumbnail(
    input_path: Path,
    thumb_path: Path,
    timeout_sec: float = 15.0,
) -> Optional[Path]:
    """Extract a single lightweight JPEG thumbnail frame (non-fatal on error)."""
    if not is_ffmpeg_available():
        return None

    ffmpeg_bin = config.ffmpeg_path or "ffmpeg"
    for seek in ("00:00:01", "00:00:00"):
        try:
            if thumb_path.exists():
                thumb_path.unlink()
            cmd = [
                ffmpeg_bin,
                "-y",
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                seek,
                "-i",
                str(input_path),
                "-frames:v",
                "1",
                "-vf",
                "scale='min(320,iw)':-2",
                "-q:v",
                "5",
                str(thumb_path),
            ]
            code, _ = await _run_ffmpeg(cmd, timeout_sec=timeout_sec)
            if code == 0 and thumb_path.is_file() and thumb_path.stat().st_size > 0:
                return thumb_path
        except Exception as e:
            logger.debug(f"Thumbnail extraction at {seek} failed: {e}")

    if thumb_path.exists():
        try:
            thumb_path.unlink()
        except OSError:
            pass
    return None


def _build_remux_cmd(
    ffmpeg_bin: str,
    input_path: Path,
    output_path: Path,
    *,
    copy_audio: bool,
    video_codec: Optional[str] = None,
) -> List[str]:
    cmd = [
        ffmpeg_bin,
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-fflags",
        "+genpts",
        "-i",
        str(input_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-sn",
        "-dn",
        "-c:v",
        "copy",
    ]
    if video_codec == "hevc":
        cmd.extend(["-tag:v", "hvc1"])
    elif video_codec == "mpeg4":
        # Unpack DivX/XviD packed B-frames common in .avi files so MP4 muxing succeeds
        cmd.extend(["-bsf:v", "mpeg4_unpack_bframes"])
    if copy_audio:
        cmd.extend(["-c:a", "copy"])
    else:
        cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ac", "2"])
    cmd.extend([
        "-avoid_negative_ts",
        "make_zero",
        "-movflags",
        "+faststart",
        "-max_muxing_queue_size",
        "1024",
        "-f",
        "mp4",
        str(output_path),
    ])
    return cmd


def _build_reencode_cmd(
    ffmpeg_bin: str,
    input_path: Path,
    output_path: Path,
    *,
    threads: int,
) -> List[str]:
    return [
        ffmpeg_bin,
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(input_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-sn",
        "-dn",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        "-threads",
        str(max(1, threads)),
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-ac",
        "2",
        "-movflags",
        "+faststart",
        "-max_muxing_queue_size",
        "1024",
        "-f",
        "mp4",
        str(output_path),
    ]


async def convert_to_mp4(
    input_path: Path,
    output_path: Path,
    *,
    allow_reencode: Optional[bool] = None,
    timeout_sec: Optional[float] = None,
    ffmpeg_threads: Optional[int] = None,
    generate_thumbnail: bool = True,
) -> ConversionResult:
    """Convert ``input_path`` to a streamable MP4 at ``output_path``.

    Uses a 3-tier strategy optimized for maximum speed and minimal RAM:
      1. ``remux``: pure ``-c:v copy -c:a copy`` (zero re-encoding).
      2. ``remux_audio_aac``: ``-c:v copy -c:a aac`` (zero video re-encoding).
      3. ``reencode_ultrafast``: ``libx264 -preset ultrafast`` (last resort only).
    """
    if not is_ffmpeg_available():
        raise ConversionError(
            f"FFmpeg binary '{config.ffmpeg_path}' not found. Install ffmpeg to enable MP4 conversion."
        )

    ffmpeg_bin = config.ffmpeg_path or "ffmpeg"
    do_reencode = config.conversion_allow_reencode if allow_reencode is None else allow_reencode
    timeout = config.conversion_timeout_sec if timeout_sec is None else timeout_sec
    threads = config.conversion_ffmpeg_threads if ffmpeg_threads is None else ffmpeg_threads

    async with _get_conversion_semaphore():
        started = time.monotonic()
        probe = await probe_video(input_path)
        video_codec = probe.video_codec if probe else None

        attempts: List[Tuple[str, List[str]]] = []
        if probe and probe.video_codec in MP4_COPY_VIDEO_CODECS:
            if probe.audio_codec is None or probe.audio_codec in MP4_COPY_AUDIO_CODECS:
                attempts.append((
                    "remux",
                    _build_remux_cmd(ffmpeg_bin, input_path, output_path, copy_audio=True, video_codec=video_codec),
                ))
                attempts.append((
                    "remux_audio_aac",
                    _build_remux_cmd(ffmpeg_bin, input_path, output_path, copy_audio=False, video_codec=video_codec),
                ))
            else:
                attempts.append((
                    "remux_audio_aac",
                    _build_remux_cmd(ffmpeg_bin, input_path, output_path, copy_audio=False, video_codec=video_codec),
                ))
            if do_reencode:
                attempts.append((
                    "reencode_ultrafast",
                    _build_reencode_cmd(ffmpeg_bin, input_path, output_path, threads=threads),
                ))
        elif probe and probe.video_codec is not None:
            if not do_reencode:
                raise ConversionError(
                    f"Video codec '{probe.video_codec}' cannot be remuxed into MP4 without re-encoding "
                    "(CONVERSION_ALLOW_REENCODE=false)."
                )
            attempts.append((
                "reencode_ultrafast",
                _build_reencode_cmd(ffmpeg_bin, input_path, output_path, threads=threads),
            ))
        else:
            attempts.append((
                "remux",
                _build_remux_cmd(ffmpeg_bin, input_path, output_path, copy_audio=True, video_codec=None),
            ))
            attempts.append((
                "remux_audio_aac",
                _build_remux_cmd(ffmpeg_bin, input_path, output_path, copy_audio=False, video_codec=None),
            ))
            if do_reencode:
                attempts.append((
                    "reencode_ultrafast",
                    _build_reencode_cmd(ffmpeg_bin, input_path, output_path, threads=threads),
                ))

        last_err = ""
        for method, cmd in attempts:
            if output_path.exists():
                try:
                    output_path.unlink()
                except OSError:
                    pass

            logger.info(f"Converting {input_path.name} -> {output_path.name} using method={method}")
            code, stderr_text = await _run_ffmpeg(cmd, timeout_sec=timeout)
            if code == 0 and output_path.is_file() and output_path.stat().st_size > 0:
                elapsed = time.monotonic() - started
                thumb_path: Optional[Path] = None
                if generate_thumbnail:
                    thumb_path = await extract_thumbnail(output_path, output_path.with_suffix(".jpg"))

                logger.info(
                    f"Converted {input_path.name} to MP4 via {method} in {elapsed:.2f}s "
                    f"({output_path.stat().st_size / (1024 * 1024):.2f} MB)"
                )
                return ConversionResult(
                    output_path=output_path,
                    method=method,
                    elapsed_sec=elapsed,
                    width=probe.width if probe else None,
                    height=probe.height if probe else None,
                    duration=probe.duration if probe else None,
                    thumbnail_path=thumb_path,
                )

            last_err = stderr_text[-500:] if stderr_text else f"exit code {code}"
            logger.warning(f"FFmpeg {method} failed for {input_path.name}: {last_err}")

        if output_path.exists():
            try:
                output_path.unlink()
            except OSError:
                pass
        raise ConversionError(f"All MP4 conversion attempts failed for {input_path.name}: {last_err}")


async def _stream_url_to_file(url: str, dest_path: Path, timeout_sec: float) -> None:
    """Stream an HTTP(S) download directly to disk in 1 MB chunks (low RAM)."""
    if httpx is None:
        raise ConversionError("httpx is required for streaming downloads.")

    timeout = httpx.Timeout(timeout_sec, connect=30.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        async with client.stream("GET", url) as resp:
            resp.raise_for_status()
            with dest_path.open("wb") as fh:
                async for chunk in resp.aiter_bytes(chunk_size=_STREAM_CHUNK_BYTES):
                    fh.write(chunk)


async def download_telegram_media(
    bot: Any,
    file_id: str,
    dest_dir: Path,
    original_name: Optional[str],
    file_size: Optional[int],
    *,
    chat_id: Optional[int] = None,
    message_id: Optional[int] = None,
    chat_username: Optional[str] = None,
) -> Tuple[Path, bool]:
    """Fetch a Telegram media file for conversion.

    Returns ``(local_path, should_delete_input)``.
    In Local Bot API mode, ``tg_file.file_path`` is already a local file on disk,
    so we return it directly (zero copy, zero extra disk space, zero RAM) and set
    ``should_delete_input=False``. When running against the standard cloud Bot API
    and a file exceeds 20 MB, automatically uses the built-in MTProto (Telethon)
    client if ``TELEGRAM_API_ID`` & ``TELEGRAM_API_HASH`` are configured.
    """
    ext = Path(original_name).suffix.lower() if original_name else ""
    if not ext or len(ext) > 10:
        ext = ".bin"

    async def _download_via_mtproto(reason: str) -> Tuple[Path, bool]:
        if is_mtproto_available() and chat_id is not None and message_id is not None:
            estimated_bytes = int(file_size * 2.2) if file_size else 0
            check_disk_space(dest_dir, estimated_bytes)
            dest_path = dest_dir / f"source{ext}"
            logger.info(
                f"Downloading message {message_id} via built-in MTProto (2 GB mode) "
                f"because {reason}"
            )
            downloaded = await download_message_media_mtproto(
                chat_id,
                message_id,
                dest_path,
                chat_username=chat_username,
            )
            return downloaded, True
        _, mtproto_reason = get_mtproto_status()
        raise FileTooLargeForApiError(
            f"{reason}. MTProto unavailable: {mtproto_reason}."
        )

    is_standard_cloud_api = (not config.bot_api_local_mode) and (not config.bot_api_base_url)
    if (
        is_standard_cloud_api
        and file_size is not None
        and file_size > STANDARD_BOT_API_DOWNLOAD_LIMIT_BYTES
    ):
        size_mb = file_size / (1024 * 1024)
        return await _download_via_mtproto(
            f"Video is {size_mb:.1f} MB, exceeding Telegram's 20 MB standard Bot API download limit"
        )

    try:
        tg_file = await bot.get_file(file_id)
    except BadRequest as e:
        if "file is too big" in str(e).lower():
            return await _download_via_mtproto(
                "Telegram rejected getFile because the file exceeds the 20 MB standard Bot API limit"
            )
        raise ConversionError(f"Failed to retrieve Telegram file info: {e}") from e

    raw_file_path = getattr(tg_file, "file_path", None)

    # Zero-copy path when Local Bot API Server already placed the file on disk
    if raw_file_path and os.path.isfile(str(raw_file_path)):
        local_src = Path(str(raw_file_path))
        src_size = local_src.stat().st_size
        check_disk_space(dest_dir, int(src_size * 1.15))
        return local_src, False

    # Remote download path: need space for both downloaded input and converted output
    estimated_bytes = int(file_size * 2.2) if file_size else 0
    check_disk_space(dest_dir, estimated_bytes)

    if ext == ".bin" and raw_file_path:
        candidate_ext = Path(str(raw_file_path)).suffix.lower()
        if candidate_ext and len(candidate_ext) <= 10:
            ext = candidate_ext

    dest_path = dest_dir / f"source{ext}"

    # Prefer low-RAM chunked streaming when we have a real HTTP(S) URL
    download_url: Optional[str] = None
    if isinstance(raw_file_path, str) and raw_file_path.startswith(("http://", "https://")):
        download_url = raw_file_path
    elif hasattr(tg_file, "_get_encoded_url"):
        try:
            candidate = tg_file._get_encoded_url()
            if isinstance(candidate, str) and candidate.startswith(("http://", "https://")):
                download_url = candidate
        except Exception:
            download_url = None

    if download_url and httpx is not None:
        await _stream_url_to_file(download_url, dest_path, timeout_sec=config.telegram_media_timeout_sec)
    else:
        await tg_file.download_to_drive(custom_path=dest_path)

    return dest_path, True


async def prepare_mp4_for_message(
    bot: Any,
    message: Any,
    temp_dir: Path,
) -> Tuple[ConversionResult, str]:
    """Download and convert a non-MP4 Telegram message to a streamable MP4 file.

    Deletes any downloaded source copy as soon as conversion finishes so peak
    disk usage stays minimal before uploading.
    """
    if not is_ffmpeg_available():
        raise ConversionError(
            f"FFmpeg binary '{config.ffmpeg_path}' not found on server. "
            "Install ffmpeg (e.g. 'sudo apt install -y ffmpeg') to enable MP4 conversion."
        )

    extracted = extract_video_media(message)
    if extracted is None:
        raise ConversionError("Message does not contain a convertible video or video document.")

    media, _ = extracted
    file_id = getattr(media, "file_id", None)
    if not file_id:
        raise ConversionError("Video media does not have a file_id.")

    original_name = getattr(media, "file_name", None)
    file_size = getattr(media, "file_size", None)
    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None)
    chat_username = getattr(chat, "username", None)
    message_id = getattr(message, "message_id", None)

    input_path, should_delete_input = await download_telegram_media(
        bot=bot,
        file_id=file_id,
        dest_dir=temp_dir,
        original_name=original_name,
        file_size=file_size,
        chat_id=chat_id,
        message_id=message_id,
        chat_username=chat_username,
    )

    output_filename = build_mp4_filename(original_name)
    output_path = temp_dir / "converted.mp4"

    try:
        result = await convert_to_mp4(input_path, output_path)
    finally:
        if should_delete_input and input_path.exists():
            try:
                input_path.unlink()
            except OSError:
                pass

    return result, output_filename

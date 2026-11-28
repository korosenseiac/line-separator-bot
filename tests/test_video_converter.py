"""Tests for fast non-MP4 to MP4 conversion and handler integration."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from bot.config import config
from bot import converter, mtproto

try:  # pragma: no cover - depends on the environment
    from telegram import ChatMember, InputMediaVideo
    from telegram.error import BadRequest

    TELEGRAM_AVAILABLE = True
except ImportError:  # pragma: no cover
    TELEGRAM_AVAILABLE = False

if TELEGRAM_AVAILABLE:
    from bot import handlers
    from bot.main import _resolve_bot_api_urls

FFMPEG_INSTALLED = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _generate_sample_video(dest: Path, *ffmpeg_args: str) -> Path:
    """Create a tiny synthetic video file with ``ffmpeg`` for integration tests."""
    cmd = [
        "ffmpeg",
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        *ffmpeg_args,
        str(dest),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Failed generating sample video {dest.name}: {proc.stderr}")
    return dest


class TestNeedsMp4Conversion(unittest.TestCase):
    """Detection matrix for non-MP4 vs already-MP4 videos."""

    def setUp(self):
        for name, value in (
            ("convert_non_mp4_to_mp4", True),
            ("convert_forwarded_only", False),
            ("include_video_documents", True),
        ):
            patcher = patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _msg(self, *, video=None, document=None, video_note=None, animation=None, forwarded=False):
        return SimpleNamespace(
            video=video,
            document=document,
            video_note=video_note,
            animation=animation,
            forward_origin=object() if forwarded else None,
        )

    def test_standard_mp4_video_is_not_converted(self):
        msg = self._msg(video=SimpleNamespace(mime_type="video/mp4", file_name="clip.mp4"))
        self.assertFalse(converter.needs_mp4_conversion(msg))

    def test_native_telegram_video_without_metadata_is_not_converted(self):
        msg = self._msg(video=SimpleNamespace(mime_type=None, file_name=None))
        self.assertFalse(converter.needs_mp4_conversion(msg))

    def test_mkv_video_is_converted(self):
        msg = self._msg(video=SimpleNamespace(mime_type="video/x-matroska", file_name="movie.mkv"))
        self.assertTrue(converter.needs_mp4_conversion(msg))

    def test_mov_video_uppercase_extension_is_converted(self):
        msg = self._msg(video=SimpleNamespace(mime_type="video/quicktime", file_name="CLIP.MOV"))
        self.assertTrue(converter.needs_mp4_conversion(msg))

    def test_mkv_document_with_octet_stream_mime_is_converted(self):
        msg = self._msg(
            document=SimpleNamespace(mime_type="application/octet-stream", file_name="episode.mkv")
        )
        self.assertTrue(converter.needs_mp4_conversion(msg))

    def test_mp4_document_is_not_converted(self):
        msg = self._msg(document=SimpleNamespace(mime_type="video/mp4", file_name="already.mp4"))
        self.assertFalse(converter.needs_mp4_conversion(msg))

    def test_ts_and_avi_documents_are_converted(self):
        for name in ("stream.ts", "old_clip.avi", "clip.webm"):
            msg = self._msg(document=SimpleNamespace(mime_type=None, file_name=name))
            self.assertTrue(converter.needs_mp4_conversion(msg), f"Expected conversion for {name}")

    def test_video_note_and_animation_are_never_converted(self):
        self.assertFalse(converter.needs_mp4_conversion(self._msg(video_note=object())))
        self.assertFalse(converter.needs_mp4_conversion(self._msg(animation=object())))

    def test_disabled_via_config(self):
        msg = self._msg(video=SimpleNamespace(mime_type="video/x-matroska", file_name="a.mkv"))
        with patch.object(config, "convert_non_mp4_to_mp4", False):
            self.assertFalse(converter.needs_mp4_conversion(msg))

    def test_forwarded_only_flag(self):
        not_fwd = self._msg(
            video=SimpleNamespace(mime_type="video/x-matroska", file_name="a.mkv"),
            forwarded=False,
        )
        fwd = self._msg(
            video=SimpleNamespace(mime_type="video/x-matroska", file_name="a.mkv"),
            forwarded=True,
        )
        with patch.object(config, "convert_forwarded_only", True):
            self.assertFalse(converter.needs_mp4_conversion(not_fwd))
            self.assertTrue(converter.needs_mp4_conversion(fwd))


class TestConverterHelpers(unittest.TestCase):
    """Filename building, disk space guard, and Bot API URL normalization."""

    def test_build_mp4_filename(self):
        self.assertEqual(converter.build_mp4_filename("movie.mkv"), "movie.mp4")
        self.assertEqual(converter.build_mp4_filename("dir/sub/clip.MOV"), "clip.mp4")
        self.assertEqual(converter.build_mp4_filename(None), "video.mp4")

    def test_check_disk_space_raises_when_low(self):
        fake_usage = SimpleNamespace(total=100, used=90, free=10 * 1024 * 1024)
        with patch("bot.converter.shutil.disk_usage", return_value=fake_usage), patch.object(
            config, "conversion_min_free_mb", 512
        ):
            with self.assertRaises(converter.InsufficientDiskSpaceError):
                converter.check_disk_space(Path("."), required_bytes=1024)

    @unittest.skipUnless(TELEGRAM_AVAILABLE, "python-telegram-bot not installed")
    def test_resolve_bot_api_urls(self):
        self.assertEqual(
            _resolve_bot_api_urls("http://127.0.0.1:8081"),
            ("http://127.0.0.1:8081/bot", "http://127.0.0.1:8081/file/bot"),
        )
        self.assertEqual(
            _resolve_bot_api_urls("http://127.0.0.1:8081/bot/"),
            ("http://127.0.0.1:8081/bot", "http://127.0.0.1:8081/file/bot"),
        )
        self.assertEqual(
            _resolve_bot_api_urls("http://host:8081", "http://files:8081/file"),
            ("http://host:8081/bot", "http://files:8081/file/bot"),
        )

    def test_get_mtproto_status_reports_exact_reason(self):
        with patch.object(config, "bot_api_local_mode", True):
            ok, reason = mtproto.get_mtproto_status()
            self.assertFalse(ok)
            self.assertIn("BOT_API_LOCAL_MODE", reason)

        with patch.object(config, "bot_api_local_mode", False), patch.object(
            mtproto, "TELETHON_AVAILABLE", False
        ):
            ok, reason = mtproto.get_mtproto_status()
            self.assertFalse(ok)
            self.assertIn("telethon", reason.lower())

        with patch.object(config, "bot_api_local_mode", False), patch.object(
            mtproto, "TELETHON_AVAILABLE", True
        ), patch.object(config, "telegram_api_id", None):
            ok, reason = mtproto.get_mtproto_status()
            self.assertFalse(ok)
            self.assertIn("TELEGRAM_API_ID", reason)

        with patch.object(config, "bot_api_local_mode", False), patch.object(
            mtproto, "TELETHON_AVAILABLE", True
        ), patch.object(config, "telegram_api_id", 12345), patch.object(
            config, "telegram_api_hash", "abc"
        ), patch.object(config, "bot_token", "123:tok"):
            ok, reason = mtproto.get_mtproto_status()
            self.assertTrue(ok)
            self.assertEqual(reason, "ready")


@unittest.skipUnless(FFMPEG_INSTALLED, "ffmpeg/ffprobe not installed")
class TestFFmpegConversionIntegration(unittest.IsolatedAsyncioTestCase):
    """Real FFmpeg + FFprobe tests for all 3 conversion tiers."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    async def test_tier1_mkv_h264_aac_uses_pure_remux_with_faststart(self):
        src = _generate_sample_video(
            self.tmp_dir / "sample.mkv",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=15",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac",
        )
        out = self.tmp_dir / "out.mp4"

        result = await converter.convert_to_mp4(src, out)

        self.assertEqual(result.method, "remux")
        self.assertTrue(out.is_file() and out.stat().st_size > 0)
        self.assertEqual(result.width, 320)
        self.assertEqual(result.height, 240)
        self.assertIsNotNone(result.thumbnail_path)
        self.assertTrue(result.thumbnail_path.is_file())

        # Verify output streams and +faststart (moov atom before mdat atom)
        probe = await converter.probe_video(out)
        self.assertEqual(probe.video_codec, "h264")
        self.assertEqual(probe.audio_codec, "aac")
        raw = out.read_bytes()
        self.assertLess(raw.find(b"moov"), raw.find(b"mdat"))

    async def test_tier2_mkv_h264_opus_copies_video_and_transcodes_audio_only(self):
        src = _generate_sample_video(
            self.tmp_dir / "opus.mkv",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=15",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "libopus",
        )
        out = self.tmp_dir / "out_opus.mp4"

        result = await converter.convert_to_mp4(src, out)

        self.assertEqual(result.method, "remux_audio_aac")
        probe = await converter.probe_video(out)
        self.assertEqual(probe.video_codec, "h264")
        self.assertEqual(probe.audio_codec, "aac")

    async def test_silent_mkv_remuxes_cleanly(self):
        src = _generate_sample_video(
            self.tmp_dir / "silent.mkv",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=160x120:rate=15",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-an",
        )
        out = self.tmp_dir / "silent.mp4"

        result = await converter.convert_to_mp4(src, out)

        self.assertEqual(result.method, "remux")
        probe = await converter.probe_video(out)
        self.assertEqual(probe.video_codec, "h264")
        self.assertIsNone(probe.audio_codec)

    async def test_tier3_vp8_webm_uses_ultrafast_fallback_when_allowed(self):
        src = _generate_sample_video(
            self.tmp_dir / "clip.webm",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=160x120:rate=15",
            "-c:v", "libvpx", "-b:v", "200k",
            "-an",
        )
        out_disallowed = self.tmp_dir / "disallowed.mp4"
        with self.assertRaises(converter.ConversionError):
            await converter.convert_to_mp4(src, out_disallowed, allow_reencode=False)

        out_allowed = self.tmp_dir / "allowed.mp4"
        result = await converter.convert_to_mp4(src, out_allowed, allow_reencode=True)
        self.assertEqual(result.method, "reencode_ultrafast")
        probe = await converter.probe_video(out_allowed)
        self.assertEqual(probe.video_codec, "h264")

    async def test_avi_h264_and_mpeg4_remux_and_msmpeg4_fallback(self):
        avi_h264 = _generate_sample_video(
            self.tmp_dir / "h264.avi",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=15",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "libmp3lame",
        )
        res_h264 = await converter.convert_to_mp4(avi_h264, self.tmp_dir / "h264.mp4")
        self.assertEqual(res_h264.method, "remux")

        avi_mpeg4 = _generate_sample_video(
            self.tmp_dir / "divx.avi",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=15",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-c:v", "mpeg4",
            "-c:a", "libmp3lame",
        )
        res_mpeg4 = await converter.convert_to_mp4(avi_mpeg4, self.tmp_dir / "divx.mp4")
        self.assertEqual(res_mpeg4.method, "remux")

        avi_msmpeg = _generate_sample_video(
            self.tmp_dir / "old.avi",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=160x120:rate=15",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-c:v", "msmpeg4v2",
            "-c:a", "libmp3lame",
        )
        res_msmpeg = await converter.convert_to_mp4(avi_msmpeg, self.tmp_dir / "old.mp4")
        self.assertEqual(res_msmpeg.method, "reencode_ultrafast")
        probe = await converter.probe_video(self.tmp_dir / "old.mp4")
        self.assertEqual(probe.video_codec, "h264")
        self.assertEqual(probe.audio_codec, "aac")


if TELEGRAM_AVAILABLE:

    class FakeTelegramFile:
        """Stand-in for ``telegram.File`` supporting both remote and local-mode paths."""

        def __init__(self, source_path: Path, *, local_mode: bool = False):
            self._source_path = source_path
            self.file_path = str(source_path) if local_mode else f"videos/{source_path.name}"
            self.download_called = False

        async def download_to_drive(self, custom_path=None):
            self.download_called = True
            dest = Path(custom_path)
            shutil.copyfile(self._source_path, dest)
            return dest

    class ConversionFakeBot:
        """Fake Telegram Bot recording copy/send/delete ordering for conversion tests."""

        def __init__(
            self,
            file_map,
            *,
            local_mode=False,
            send_video_ok=True,
            delete_ok=True,
        ):
            self.id = 999
            self.calls = []
            self.thread_calls = []
            self.sent_video_kwargs = []
            self.sent_media_groups = []
            self.created_message_ids = []
            self._file_map = file_map
            self._local_mode = local_mode
            self._send_video_ok = send_video_ok
            self._delete_ok = delete_ok
            self._next_id = 700
            self.tg_files = {}

        def call_names(self):
            return [name for name, _ in self.calls]

        def _alloc_id(self):
            self._next_id += 1
            self.created_message_ids.append(self._next_id)
            return self._next_id

        async def get_chat_member(self, chat_id, user_id):
            self.calls.append(("get_chat_member", user_id))
            member = MagicMock()
            member.status = ChatMember.ADMINISTRATOR
            member.can_delete_messages = True
            return member

        async def get_file(self, file_id):
            self.calls.append(("get_file", file_id))
            tg_file = FakeTelegramFile(self._file_map[file_id], local_mode=self._local_mode)
            self.tg_files[file_id] = tg_file
            return tg_file

        async def send_message(self, chat_id, text, message_thread_id=None):
            self.calls.append(("send_message", text))
            self.thread_calls.append(("send_message", message_thread_id))
            return MagicMock(message_id=self._alloc_id())

        async def send_video(self, **kwargs):
            self.calls.append(("send_video", kwargs.get("filename")))
            self.thread_calls.append(("send_video", kwargs.get("message_thread_id")))
            self.sent_video_kwargs.append(kwargs)
            if not self._send_video_ok:
                raise BadRequest("Upload failed")
            return MagicMock(message_id=self._alloc_id())

        async def send_media_group(self, chat_id, media, message_thread_id=None):
            self.calls.append(("send_media_group", len(media)))
            self.thread_calls.append(("send_media_group", message_thread_id))
            self.sent_media_groups.append(media)
            return [MagicMock(message_id=self._alloc_id()) for _ in media]

        async def copy_message(self, chat_id, from_chat_id, message_id, message_thread_id=None):
            self.calls.append(("copy_message", message_id))
            self.thread_calls.append(("copy_message", message_thread_id))
            return MagicMock(message_id=self._alloc_id())

        async def copy_messages(self, chat_id, from_chat_id, message_ids, message_thread_id=None):
            self.calls.append(("copy_messages", tuple(message_ids)))
            self.thread_calls.append(("copy_messages", message_thread_id))
            return [MagicMock(message_id=self._alloc_id()) for _ in message_ids]

        async def delete_message(self, chat_id, message_id):
            self.calls.append(("delete_message", message_id))
            if not self._delete_ok and message_id not in self.created_message_ids:
                raise BadRequest("Not enough rights to delete")
            return True

    @unittest.skipUnless(FFMPEG_INSTALLED, "ffmpeg/ffprobe not installed")
    class TestHandlerMp4ConversionFlow(unittest.IsolatedAsyncioTestCase):
        """End-to-end tests wiring ``bot.handlers`` with real FFmpeg remuxing."""

        def setUp(self):
            handlers._chat_state.clear()
            handlers._flood_until.clear()
            handlers._last_call_at.clear()
            handlers._permission_cache.clear()
            self._tmp = tempfile.TemporaryDirectory()
            self.tmp_dir = Path(self._tmp.name)
            self.addCleanup(self._tmp.cleanup)

            self.sample_mkv = _generate_sample_video(
                self.tmp_dir / "input.mkv",
                "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=15",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac",
            )

            for name, value in (
                ("bot_mode", "repost"),
                ("convert_non_mp4_to_mp4", True),
                ("convert_forwarded_only", False),
                ("conversion_allow_reencode", True),
                ("conversion_min_free_mb", 0),
                ("bot_api_local_mode", False),
                ("bot_api_base_url", ""),
                ("min_send_interval_sec", 0.0),
                ("permission_cache_ttl_sec", 300.0),
            ):
                patcher = patch.object(config, name, value)
                patcher.start()
                self.addCleanup(patcher.stop)

        def _mkv_message(self, message_id=101, file_id="mkv_1", file_size=500_000, caption="Hello"):
            return SimpleNamespace(
                message_id=message_id,
                chat=MagicMock(id=-1000),
                video=None,
                video_note=None,
                animation=None,
                document=SimpleNamespace(
                    file_id=file_id,
                    mime_type="video/x-matroska",
                    file_name="movie.mkv",
                    file_size=file_size,
                ),
                media_group_id=None,
                caption=caption,
                caption_entities=None,
                has_spoiler=False,
                forward_origin=object(),
            )

        def _mp4_message(self, message_id=102, file_id="mp4_1"):
            return SimpleNamespace(
                message_id=message_id,
                chat=MagicMock(id=-1000),
                video=SimpleNamespace(
                    file_id=file_id,
                    mime_type="video/mp4",
                    file_name="already.mp4",
                    file_size=400_000,
                    width=320,
                    height=240,
                    duration=1,
                ),
                video_note=None,
                animation=None,
                document=None,
                media_group_id=None,
                caption=None,
                caption_entities=None,
                has_spoiler=False,
                forward_origin=object(),
            )

        async def test_non_mp4_video_is_converted_and_uploaded_before_original_deleted(self):
            bot = ConversionFakeBot({"mkv_1": self.sample_mkv})
            msg = self._mkv_message(101, "mkv_1", caption="My MKV")

            await handlers.process_single_video(-1000, msg, SimpleNamespace(bot=bot))

            names = bot.call_names()
            self.assertIn("send_video", names)
            self.assertNotIn("copy_message", names)
            self.assertLess(names.index("send_video"), names.index("delete_message"))
            self.assertIn(("delete_message", 101), bot.calls)

            sent_kw = bot.sent_video_kwargs[0]
            self.assertEqual(sent_kw["filename"], "movie.mp4")
            self.assertEqual(sent_kw["caption"], "My MKV")
            self.assertTrue(sent_kw["supports_streaming"])
            self.assertIsInstance(sent_kw["video"], Path)
            # Temp directory must be cleaned up after processing
            self.assertFalse(sent_kw["video"].exists())

            top, bottom = handlers.get_active_separators_for_chat(-1000)
            sep_lines = [p for n, p in bot.calls if n == "send_message"]
            self.assertEqual(sep_lines, [top, bottom])

        async def test_already_mp4_video_uses_instant_copy_without_conversion(self):
            bot = ConversionFakeBot({})
            msg = self._mp4_message(102, "mp4_1")

            await handlers.process_single_video(-1000, msg, SimpleNamespace(bot=bot))

            names = bot.call_names()
            self.assertIn("copy_message", names)
            self.assertNotIn("get_file", names)
            self.assertNotIn("send_video", names)

        async def test_large_video_over_20mb_on_standard_api_falls_back_to_copy(self):
            bot = ConversionFakeBot({"mkv_big": self.sample_mkv})
            msg = self._mkv_message(103, "mkv_big", file_size=2 * 1024 * 1024 * 1024)

            await handlers.process_single_video(-1000, msg, SimpleNamespace(bot=bot))

            names = bot.call_names()
            self.assertNotIn("get_file", names)
            self.assertNotIn("send_video", names)
            self.assertIn("copy_message", names)
            self.assertIn(("delete_message", 103), bot.calls)

        async def test_2gb_video_in_local_bot_api_mode_uses_zero_copy_local_path(self):
            bot = ConversionFakeBot({"mkv_2gb": self.sample_mkv}, local_mode=True)
            msg = self._mkv_message(104, "mkv_2gb", file_size=2 * 1024 * 1024 * 1024)

            with patch.object(config, "bot_api_local_mode", True):
                await handlers.process_single_video(-1000, msg, SimpleNamespace(bot=bot))

            self.assertIn("send_video", bot.call_names())
            # Zero-copy: download_to_drive was NOT called and source file was NOT deleted
            self.assertFalse(bot.tg_files["mkv_2gb"].download_called)
            self.assertTrue(self.sample_mkv.exists())
            self.assertIn(("delete_message", 104), bot.calls)

        async def test_send_video_failure_falls_back_to_copy_message_without_losing_video(self):
            bot = ConversionFakeBot({"mkv_1": self.sample_mkv}, send_video_ok=False)
            msg = self._mkv_message(105, "mkv_1")

            await handlers.process_single_video(-1000, msg, SimpleNamespace(bot=bot))

            names = bot.call_names()
            self.assertIn("send_video", names)
            self.assertIn("copy_message", names)
            self.assertIn(("delete_message", 105), bot.calls)
            top, bottom = handlers.get_active_separators_for_chat(-1000)
            sep_lines = [p for n, p in bot.calls if n == "send_message"]
            self.assertEqual(sep_lines, [top, bottom])

        async def test_delete_refused_after_upload_rolls_back_converted_video(self):
            bot = ConversionFakeBot({"mkv_1": self.sample_mkv}, delete_ok=False)
            msg = self._mkv_message(106, "mkv_1")

            await handlers.process_single_video(-1000, msg, SimpleNamespace(bot=bot))

            self.assertIn("send_video", bot.call_names())
            self.assertIn(("delete_message", 106), bot.calls)
            # Bot must delete its own uploaded video so there is no duplicate
            uploaded_ids = [
                mid for mid in bot.created_message_ids
                if ("delete_message", mid) in bot.calls
            ]
            self.assertTrue(uploaded_ids)

        async def test_mixed_album_converts_mkv_and_sends_media_group(self):
            bot = ConversionFakeBot({"mkv_1": self.sample_mkv})
            msgs = [self._mkv_message(201, "mkv_1"), self._mp4_message(202, "mp4_1")]

            await handlers.process_media_group(-1000, msgs, SimpleNamespace(bot=bot))

            names = bot.call_names()
            self.assertIn("send_media_group", names)
            self.assertLess(names.index("send_media_group"), names.index("delete_message"))
            self.assertIn(("delete_message", 201), bot.calls)
            self.assertIn(("delete_message", 202), bot.calls)

            media_items = bot.sent_media_groups[0]
            self.assertEqual(len(media_items), 2)
            self.assertTrue(all(isinstance(item, InputMediaVideo) for item in media_items))

        async def test_forum_topic_avi_conversion_and_separators_stay_in_topic(self):
            avi_src = _generate_sample_video(
                self.tmp_dir / "topic_clip.avi",
                "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=15",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                "-c:v", "mpeg4",
                "-c:a", "libmp3lame",
            )
            bot = ConversionFakeBot({"avi_1": avi_src})
            msg = SimpleNamespace(
                message_id=301,
                chat=SimpleNamespace(id=-1000, is_forum=True),
                is_topic_message=True,
                message_thread_id=42,
                video=None,
                video_note=None,
                animation=None,
                document=SimpleNamespace(
                    file_id="avi_1",
                    mime_type="video/x-msvideo",
                    file_name="topic_clip.avi",
                    file_size=500_000,
                ),
                media_group_id=None,
                caption="In topic",
                caption_entities=None,
                has_spoiler=False,
                forward_origin=object(),
            )

            await handlers.process_single_video(-1000, msg, SimpleNamespace(bot=bot))

            self.assertIn("send_video", bot.call_names())
            self.assertEqual(bot.sent_video_kwargs[0]["filename"], "topic_clip.mp4")
            # Every single outgoing message (top line, converted video, bottom line) must target topic 42
            self.assertEqual(
                bot.thread_calls,
                [
                    ("send_message", 42),
                    ("send_video", 42),
                    ("send_message", 42),
                ],
            )
            self.assertIn(("delete_message", 301), bot.calls)

        async def test_forum_topic_mp4_and_independent_separator_state_per_topic(self):
            bot = ConversionFakeBot({})
            msg_topic_a = SimpleNamespace(
                message_id=401,
                chat=SimpleNamespace(id=-1000, is_forum=True),
                is_topic_message=True,
                message_thread_id=42,
                video=SimpleNamespace(file_id="mp4_a", mime_type="video/mp4", file_name="a.mp4"),
                video_note=None,
                animation=None,
                document=None,
                media_group_id=None,
            )
            msg_topic_b = SimpleNamespace(
                message_id=402,
                chat=SimpleNamespace(id=-1000, is_forum=True),
                is_topic_message=True,
                message_thread_id=99,
                video=SimpleNamespace(file_id="mp4_b", mime_type="video/mp4", file_name="b.mp4"),
                video_note=None,
                animation=None,
                document=None,
                media_group_id=None,
            )
            msg_general = SimpleNamespace(
                message_id=403,
                chat=SimpleNamespace(id=-1000, is_forum=True),
                is_topic_message=False,
                message_thread_id=1,
                video=SimpleNamespace(file_id="mp4_g", mime_type="video/mp4", file_name="g.mp4"),
                video_note=None,
                animation=None,
                document=None,
                media_group_id=None,
            )

            self.assertEqual(handlers.get_message_thread_id(msg_topic_a), 42)
            self.assertEqual(handlers.get_message_thread_id(msg_topic_b), 99)
            self.assertIsNone(handlers.get_message_thread_id(msg_general))

            await handlers.process_single_video(-1000, msg_topic_a, SimpleNamespace(bot=bot))
            await handlers.process_single_video(-1000, msg_topic_b, SimpleNamespace(bot=bot))
            await handlers.process_single_video(-1000, msg_general, SimpleNamespace(bot=bot))

            # Each topic independently gets [top, copy, bottom] in its own thread
            self.assertEqual(
                bot.thread_calls,
                [
                    ("send_message", 42), ("copy_message", 42), ("send_message", 42),
                    ("send_message", 99), ("copy_message", 99), ("send_message", 99),
                    ("send_message", None), ("copy_message", None), ("send_message", None),
                ],
            )

        async def test_mtproto_2gb_download_and_upload_in_topic(self):
            avi_src = _generate_sample_video(
                self.tmp_dir / "huge.avi",
                "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=15",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "libmp3lame",
            )
            bot = ConversionFakeBot({})
            msg = SimpleNamespace(
                message_id=501,
                chat=SimpleNamespace(id=-1000, is_forum=True),
                is_topic_message=True,
                message_thread_id=77,
                video=None,
                video_note=None,
                animation=None,
                document=SimpleNamespace(
                    file_id="avi_2gb",
                    mime_type="video/x-msvideo",
                    file_name="huge.avi",
                    file_size=2 * 1024 * 1024 * 1024,
                ),
                media_group_id=None,
                caption="2GB AVI",
                caption_entities=None,
                has_spoiler=False,
                forward_origin=object(),
            )

            uploaded_calls = []

            async def fake_mtproto_download(chat_id, message_id, dest_path, **kwargs):
                shutil.copyfile(avi_src, dest_path)
                return dest_path

            async def fake_mtproto_upload(chat_id, video_path, **kwargs):
                uploaded_calls.append((chat_id, video_path.exists(), kwargs))
                return 9001

            with patch("bot.converter.is_mtproto_available", return_value=True), \
                 patch("bot.converter.download_message_media_mtproto", side_effect=fake_mtproto_download), \
                 patch("bot.handlers.is_mtproto_available", return_value=True), \
                 patch("bot.handlers.STANDARD_BOT_API_UPLOAD_LIMIT_BYTES", 1024), \
                 patch("bot.handlers.upload_video_mtproto", side_effect=fake_mtproto_upload):
                await handlers.process_single_video(-1000, msg, SimpleNamespace(bot=bot))

            self.assertEqual(len(uploaded_calls), 1)
            up_chat_id, existed_during_upload, up_kw = uploaded_calls[0]
            self.assertEqual(up_chat_id, -1000)
            self.assertTrue(existed_during_upload)
            self.assertEqual(up_kw["message_thread_id"], 77)
            self.assertEqual(up_kw["caption"], "2GB AVI")
            self.assertIn(("delete_message", 501), bot.calls)
            self.assertEqual(
                bot.thread_calls,
                [("send_message", 77), ("send_message", 77)],
            )


if __name__ == "__main__":
    unittest.main()

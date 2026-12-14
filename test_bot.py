import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import bot


class TestVoiceAnnouncerBot(unittest.TestCase):
    def test_ffmpeg_executable_exists(self) -> None:
        exe = bot.get_ffmpeg_executable()
        self.assertTrue(exe)
        self.assertTrue(Path(exe).exists())

    def test_cache_table_stores_username_char_count_and_voice_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            table = bot.TTSCacheTable(
                db_path=tmp / "cache_table.db",
                cache_dir=tmp / "audio",
            )
            path1, chars1 = table.get_or_create("Alex", "Alex", lang="en")
            self.assertEqual(chars1, 4)
            self.assertTrue(Path(path1).exists())
            self.assertGreater(Path(path1).stat().st_size, 0)

            with closing(sqlite3.connect(table.db_path)) as conn:
                row = conn.execute(
                    "SELECT user_name, char_count, voice_file FROM tts_cache WHERE user_name = ?",
                    ("Alex",),
                ).fetchone()
            self.assertEqual(row, ("Alex", 4, path1))

            with patch("bot.gTTS") as mock_gtts:
                path2, chars2 = table.get_or_create("Alex", "Alex", lang="en")
                mock_gtts.assert_not_called()
            self.assertEqual((path1, chars1), (path2, chars2))


class TestVoiceStateEvents(unittest.IsolatedAsyncioTestCase):
    def _make_bot(self, tmpdir: str, *, settle_seconds: float = 0.05) -> bot.VoiceAnnouncerBot:
        tmp = Path(tmpdir)
        table = bot.TTSCacheTable(
            db_path=tmp / "cache_table.db",
            cache_dir=tmp / "audio",
        )
        return bot.VoiceAnnouncerBot(
            settle_seconds=settle_seconds,
            priority_window_seconds=0.6,
            cache_table=table,
        )

    async def test_bot_ignores_other_bots(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            client = self._make_bot(tmpdir)
            client._announce_join = AsyncMock()
            member = MagicMock(bot=True)
            await client.on_voice_state_update(member, MagicMock(channel=None), MagicMock(channel=MagicMock()))
            await asyncio.sleep(0.1)
            client._announce_join.assert_not_awaited()

    async def test_rapid_channel_switch_only_announces_stayed_channel(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            client = self._make_bot(tmpdir, settle_seconds=0.12)
            client._announce_join = AsyncMock()

            vc1 = MagicMock(guild=MagicMock(id=123))
            vc2 = MagicMock(guild=MagicMock(id=123))
            vc3 = MagicMock(guild=MagicMock(id=123))

            member = MagicMock(bot=False, display_name="Alex", id=42)
            member.guild = MagicMock(id=123, voice_client=None)
            member.voice = MagicMock(channel=vc3)

            await client.on_voice_state_update(member, MagicMock(channel=None), MagicMock(channel=vc1))
            await asyncio.sleep(0.03)
            await client.on_voice_state_update(member, MagicMock(channel=vc1), MagicMock(channel=vc2))
            await asyncio.sleep(0.03)
            await client.on_voice_state_update(member, MagicMock(channel=vc2), MagicMock(channel=vc3))

            await asyncio.sleep(0.2)
            client._announce_join.assert_awaited_once_with(member, vc3)

    async def test_priority_within_0_6s_speaks_shorter_username_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            client = self._make_bot(tmpdir, settle_seconds=0.1)
            announced: list[str] = []

            async def fake_announce(member: MagicMock, channel: MagicMock) -> None:
                announced.append(member.display_name)

            client._announce_join = fake_announce  # type: ignore[method-assign]

            guild = MagicMock(id=123, voice_client=None)
            channel = MagicMock(guild=guild)

            long_user = MagicMock(bot=False, display_name="Christopher", id=1, guild=guild)
            long_user.voice = MagicMock(channel=channel)
            short_user = MagicMock(bot=False, display_name="Al", id=2, guild=guild)
            short_user.voice = MagicMock(channel=channel)

            await client.on_voice_state_update(long_user, MagicMock(channel=None), MagicMock(channel=channel))
            await asyncio.sleep(0.03)  # within 0.6s window
            await client.on_voice_state_update(short_user, MagicMock(channel=None), MagicMock(channel=channel))

            await asyncio.sleep(0.25)
            self.assertEqual(announced, ["Al", "Christopher"])

    async def test_priority_outside_window_speaks_first_joiner_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            table = bot.TTSCacheTable(db_path=tmp / "cache_table.db", cache_dir=tmp / "audio")
            client = bot.VoiceAnnouncerBot(
                settle_seconds=0.05,
                priority_window_seconds=0.08,
                cache_table=table,
            )
            announced: list[str] = []

            async def fake_announce(member: MagicMock, channel: MagicMock) -> None:
                announced.append(member.display_name)

            client._announce_join = fake_announce  # type: ignore[method-assign]

            guild = MagicMock(id=123, voice_client=None)
            channel = MagicMock(guild=guild)

            long_user = MagicMock(bot=False, display_name="Christopher", id=1, guild=guild)
            long_user.voice = MagicMock(channel=channel)
            short_user = MagicMock(bot=False, display_name="Al", id=2, guild=guild)
            short_user.voice = MagicMock(channel=channel)

            await client.on_voice_state_update(long_user, MagicMock(channel=None), MagicMock(channel=channel))
            await asyncio.sleep(0.12)  # outside 0.08s window
            await client.on_voice_state_update(short_user, MagicMock(channel=None), MagicMock(channel=channel))

            await asyncio.sleep(0.15)
            self.assertEqual(announced, ["Christopher", "Al"])

    async def test_announcement_timeout_resets_and_continues_to_next(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            table = bot.TTSCacheTable(db_path=tmp / "cache_table.db", cache_dir=tmp / "audio")
            client = bot.VoiceAnnouncerBot(
                settle_seconds=0.05,
                priority_window_seconds=0.05,
                announce_timeout_seconds=0.1,
                cache_table=table,
            )
            client._reset_voice_client = AsyncMock()
            announced: list[str] = []

            async def flaky_announce(member: MagicMock, channel: MagicMock) -> None:
                if member.display_name == "StuckUser":
                    await asyncio.sleep(0.5)
                announced.append(member.display_name)

            client._announce_join = flaky_announce  # type: ignore[method-assign]

            guild = MagicMock(id=123, voice_client=None)
            channel = MagicMock(guild=guild)

            stuck = MagicMock(bot=False, display_name="StuckUser", id=1, guild=guild)
            stuck.voice = MagicMock(channel=channel)
            next_user = MagicMock(bot=False, display_name="Sam", id=2, guild=guild)
            next_user.voice = MagicMock(channel=channel)

            await client.on_voice_state_update(stuck, MagicMock(channel=None), MagicMock(channel=channel))
            await asyncio.sleep(0.08)
            await client.on_voice_state_update(next_user, MagicMock(channel=None), MagicMock(channel=channel))

            await asyncio.sleep(0.35)
            client._reset_voice_client.assert_awaited_once_with(guild)
            self.assertEqual(announced, ["Sam"])


if __name__ == "__main__":
    unittest.main()

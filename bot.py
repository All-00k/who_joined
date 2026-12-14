import asyncio
import hashlib
import logging
import os
import shutil
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import discord
import imageio_ffmpeg
from dotenv import load_dotenv
from gtts import gTTS

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("vc_announcer")

CACHE_DIR = Path(__file__).parent / ".tts_cache"
CACHE_DB_PATH = CACHE_DIR / "cache_table.db"


def get_ffmpeg_executable() -> str:
    """Return a working ffmpeg binary path, preferring system PATH then imageio-ffmpeg."""
    return shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()


class TTSCacheTable:
    """SQLite-backed cache table storing user_name, char_count, and voice_file."""

    def __init__(self, db_path: Path = CACHE_DB_PATH, cache_dir: Path = CACHE_DIR) -> None:
        self.db_path = db_path
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> closing[sqlite3.Connection]:
        return closing(sqlite3.connect(self.db_path))

    def _init_db(self) -> None:
        with self._connect() as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tts_cache (
                    cache_key TEXT PRIMARY KEY,
                    user_name TEXT NOT NULL,
                    char_count INTEGER NOT NULL,
                    lang TEXT NOT NULL,
                    message TEXT NOT NULL,
                    voice_file TEXT NOT NULL
                )
                """
            )

    @staticmethod
    def _make_key(user_name: str, message: str, lang: str) -> str:
        return hashlib.sha256(f"{lang}:{user_name}:{message}".encode("utf-8")).hexdigest()[:16]

    def get(self, user_name: str, message: str, lang: str = "en") -> tuple[str, int] | None:
        """Return (voice_file, char_count) if cached and file exists on disk."""
        key = self._make_key(user_name, message, lang)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT voice_file, char_count FROM tts_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        voice_file, char_count = row
        path = Path(voice_file)
        if path.exists() and path.stat().st_size > 0:
            return voice_file, char_count
        return None

    def get_or_create(self, user_name: str, message: str, lang: str = "en") -> tuple[str, int]:
        """Retrieve cached voice file or generate and record it in the cache table."""
        cached = self.get(user_name, message, lang)
        if cached is not None:
            return cached

        key = self._make_key(user_name, message, lang)
        char_count = len(user_name)
        target = self.cache_dir / f"{key}.mp3"
        tmp_path = target.with_suffix(".tmp.mp3")
        try:
            tts = gTTS(text=message, lang=lang)
            tts.save(str(tmp_path))
            tmp_path.replace(target)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

        with self._connect() as conn, conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO tts_cache
                    (cache_key, user_name, char_count, lang, message, voice_file)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (key, user_name, char_count, lang, message, str(target)),
            )
        return str(target), char_count


@dataclass
class PendingJoin:
    member: discord.Member
    channel: discord.VoiceChannel | discord.StageChannel
    join_time: float
    char_count: int
    settled: bool = False
    task: asyncio.Task[None] | None = None


class VoiceAnnouncerBot(discord.Client):
    """Discord bot that joins voice channels and announces users via TTS."""

    def __init__(
        self,
        *,
        announce_template: str = "{name}",
        tts_lang: str = "en",
        auto_leave: bool = True,
        settle_seconds: float = 1.2,
        priority_window_seconds: float = 0.6,
        announce_timeout_seconds: float = 3.5,
        cache_table: TTSCacheTable | None = None,
    ) -> None:
        intents = discord.Intents.default()
        intents.guilds = True
        intents.voice_states = True
        super().__init__(intents=intents)

        self.announce_template = announce_template
        self.tts_lang = tts_lang
        self.auto_leave = auto_leave
        self.settle_seconds = settle_seconds
        self.priority_window_seconds = priority_window_seconds
        self.announce_timeout_seconds = announce_timeout_seconds
        self.cache_table = cache_table or TTSCacheTable()
        self.ffmpeg_path = get_ffmpeg_executable()
        self._guild_locks: dict[int, asyncio.Lock] = {}
        self._pending_joins: dict[tuple[int, int], PendingJoin] = {}
        self._guild_flush_tasks: dict[int, asyncio.Task[None]] = {}

    def _get_lock(self, guild_id: int) -> asyncio.Lock:
        lock = self._guild_locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._guild_locks[guild_id] = lock
        return lock

    async def on_ready(self) -> None:
        logger.info("Logged in as %s (ID: %s)", self.user, self.user.id if self.user else "?")
        logger.info("Using ffmpeg at: %s", self.ffmpeg_path)

    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if member.bot:
            return

        key = (member.guild.id, member.id)

        # User joined or switched into a voice channel
        if after.channel is not None and before.channel != after.channel:
            existing = self._pending_joins.pop(key, None)
            if existing is not None and existing.task is not None and not existing.task.done():
                existing.task.cancel()

            entry = PendingJoin(
                member=member,
                channel=after.channel,
                join_time=time.monotonic(),
                char_count=len(member.display_name),
            )
            entry.task = asyncio.create_task(self._settle_and_enqueue(entry, key))
            self._pending_joins[key] = entry
            return

        # User left voice completely: cancel any unsettled join and leave if channel is empty
        if after.channel is None and before.channel is not None:
            existing = self._pending_joins.pop(key, None)
            if existing is not None and existing.task is not None and not existing.task.done():
                existing.task.cancel()

            if self.auto_leave:
                await self._leave_if_empty(before.channel)

    async def _settle_and_enqueue(self, entry: PendingJoin, key: tuple[int, int]) -> None:
        try:
            # Wait 1.2s (default) to confirm the user stayed in this VC instead of hopping
            await asyncio.sleep(self.settle_seconds)
            if entry.member.voice is None or entry.member.voice.channel != entry.channel:
                self._pending_joins.pop(key, None)
                return

            entry.settled = True
            self._schedule_guild_flush(entry.channel.guild.id)
        except asyncio.CancelledError:
            if self._pending_joins.get(key) is entry:
                self._pending_joins.pop(key, None)

    def _schedule_guild_flush(self, guild_id: int) -> None:
        task = self._guild_flush_tasks.get(guild_id)
        if task is None or task.done():
            self._guild_flush_tasks[guild_id] = asyncio.create_task(self._flush_guild_queue(guild_id))

    def _next_priority_batch(self, guild_id: int) -> list[PendingJoin]:
        """Select settled joins for `guild_id`, prioritizing earliest joiner with <=0.6s char-count tiebreak."""
        settled = [
            entry
            for (gid, _), entry in self._pending_joins.items()
            if gid == guild_id and entry.settled
        ]
        if not settled:
            return []

        earliest_time = min(e.join_time for e in settled)
        # If any unsettled user in this guild joined within the 0.6s window of earliest_time,
        # let the caller know by returning [] when we should wait briefly for them to settle.
        batch = [e for e in settled if e.join_time - earliest_time <= self.priority_window_seconds]
        batch.sort(key=lambda e: (e.char_count, e.join_time))
        return batch

    def _has_settling_peer_in_window(self, guild_id: int, earliest_time: float) -> bool:
        return any(
            gid == guild_id
            and not entry.settled
            and 0 <= entry.join_time - earliest_time <= self.priority_window_seconds
            for (gid, _), entry in self._pending_joins.items()
        )

    async def _flush_guild_queue(self, guild_id: int) -> None:
        lock = self._get_lock(guild_id)
        async with lock:
            while True:
                settled = [
                    e for (gid, _), e in self._pending_joins.items() if gid == guild_id and e.settled
                ]
                if not settled:
                    break

                earliest_time = min(e.join_time for e in settled)
                # Wait briefly if another user joined within 0.6s and is still finishing their settle timer
                while self._has_settling_peer_in_window(guild_id, earliest_time):
                    await asyncio.sleep(0.05)

                batch = self._next_priority_batch(guild_id)
                if not batch:
                    break

                for entry in batch:
                    self._pending_joins.pop((guild_id, entry.member.id), None)
                    try:
                        await asyncio.wait_for(
                            self._announce_join(entry.member, entry.channel),
                            timeout=self.announce_timeout_seconds,
                        )
                    except asyncio.TimeoutError:
                        logger.warning(
                            "Announcement for %s timed out after %.1fs; resetting voice state",
                            entry.member.display_name,
                            self.announce_timeout_seconds,
                        )
                        await self._reset_voice_client(entry.channel.guild)

    async def _reset_voice_client(self, guild: discord.Guild) -> None:
        """Stop playback and force-disconnect without blocking so the queue can move on."""
        vc = guild.voice_client
        if vc is None:
            return
        try:
            if vc.is_playing():
                vc.stop()
        except Exception:
            pass
        try:
            await asyncio.wait_for(vc.disconnect(force=True), timeout=1.0)
        except Exception:
            pass

    async def _ensure_connected(
        self, channel: discord.VoiceChannel | discord.StageChannel
    ) -> discord.VoiceClient:
        vc = channel.guild.voice_client
        if vc is not None and vc.is_connected():
            if vc.channel != channel:
                try:
                    # Bound move_to so discord.py never stalls for its 30s default timeout
                    await asyncio.wait_for(vc.move_to(channel), timeout=1.5)
                    for _ in range(20):
                        if vc.channel == channel or not vc.is_connected():
                            break
                        await asyncio.sleep(0.05)
                except (asyncio.TimeoutError, discord.ClientException):
                    logger.warning("Voice move_to timed out for #%s; reconnecting", channel.name)
                    await self._reset_voice_client(channel.guild)
                    vc = await channel.connect(timeout=3.0, reconnect=False)
                    await asyncio.sleep(0.2)
                    return vc

                if not vc.is_connected() or vc.channel != channel:
                    await self._reset_voice_client(channel.guild)
                    vc = await channel.connect(timeout=3.0, reconnect=False)
                    await asyncio.sleep(0.2)
            return vc

        if vc is not None:
            await self._reset_voice_client(channel.guild)

        vc = await channel.connect(timeout=3.0, reconnect=False)
        # Brief pause so Discord finishes voice handshake before audio starts
        await asyncio.sleep(0.2)
        return vc

    async def _play_audio_file(self, vc: discord.VoiceClient, file_path: str) -> None:
        loop = asyncio.get_running_loop()
        done = asyncio.Event()
        playback_error: list[Exception] = []

        def after_playback(err: Exception | None) -> None:
            if err is not None:
                playback_error.append(err)
            loop.call_soon_threadsafe(done.set)

        source = discord.FFmpegPCMAudio(file_path, executable=self.ffmpeg_path)
        vc.play(source, after=after_playback)
        await done.wait()

        if playback_error:
            raise playback_error[0]

    async def _announce_join(
        self,
        member: discord.Member,
        channel: discord.VoiceChannel | discord.StageChannel,
    ) -> None:
        # Skip stale announcements if the member already moved or left
        if member.voice is None or member.voice.channel != channel:
            return

        try:
            spoken_name = member.display_name
            message = self.announce_template.format(name=spoken_name)
            logger.info(
                "Announcing in #%s (%s): %s (chars=%d)",
                channel.name,
                channel.guild.name,
                message,
                len(spoken_name),
            )

            # Connect and retrieve/generate cached TTS audio concurrently
            vc, (audio_path, _) = await asyncio.gather(
                self._ensure_connected(channel),
                asyncio.to_thread(self.cache_table.get_or_create, spoken_name, message, self.tts_lang),
            )
            if vc.is_playing():
                vc.stop()

            await self._play_audio_file(vc, audio_path)
        except discord.Forbidden:
            logger.warning(
                "Missing permission to connect or speak in #%s (%s)",
                channel.name,
                channel.guild.name,
            )
        except Exception:
            logger.exception(
                "Failed to announce %s in #%s", member.display_name, channel.name
            )

    async def _leave_if_empty(
        self, channel: discord.VoiceChannel | discord.StageChannel
    ) -> None:
        lock = self._get_lock(channel.guild.id)
        async with lock:
            vc = channel.guild.voice_client
            if vc is None or not vc.is_connected() or vc.channel != channel:
                return

            human_members = [m for m in channel.members if not m.bot]
            if not human_members:
                logger.info("Leaving empty channel #%s (%s)", channel.name, channel.guild.name)
                await vc.disconnect(force=False)


def main() -> None:
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise RuntimeError(
            "DISCORD_TOKEN is not set. Copy .env.example to .env and add your bot token."
        )

    announce_template = os.getenv("ANNOUNCE_TEMPLATE", "{name}")
    tts_lang = os.getenv("TTS_LANG", "en")
    auto_leave = os.getenv("AUTO_LEAVE", "true").strip().lower() in {"1", "true", "yes", "on"}
    settle_seconds = float(os.getenv("JOIN_SETTLE_SECONDS", "1.2"))
    priority_window_seconds = float(os.getenv("PRIORITY_WINDOW_SECONDS", "0.6"))
    announce_timeout_seconds = float(os.getenv("ANNOUNCE_TIMEOUT_SECONDS", "3.5"))

    bot = VoiceAnnouncerBot(
        announce_template=announce_template,
        tts_lang=tts_lang,
        auto_leave=auto_leave,
        settle_seconds=settle_seconds,
        priority_window_seconds=priority_window_seconds,
        announce_timeout_seconds=announce_timeout_seconds,
    )
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()

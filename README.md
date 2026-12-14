# who_joined - Discord Voice Channel Announcer Bot

A Python Discord bot built with `discord.py` that automatically joins a voice channel when a user enters and speaks their username using Text-to-Speech (TTS).

## Features

- **Auto-join and announce**: Automatically joins the voice channel when a user stays for at least 1.2 seconds and speaks their display name.
- **SQLite TTS cache table**: Stores `user_name`, `char_count`, and `voice_file` in `.tts_cache/cache_table.db` so repeat users are announced without regenerating audio.
- **Priority queue**: Announces users in first-joined order. If multiple users join at the same time or within 0.6 seconds, the bot prioritizes the user with fewer characters in their username first.
- **Rapid VC hopping protection**: Ignores users who hop between channels faster than the settle window (default `1.2` seconds).
- **Hard 3.5s announcement timeout**: Bounds each announcement to 3.5 seconds and resets the voice client cleanly if Discord stalls, then moves on to the next queued user.
- **Auto-leave**: Disconnects automatically when all human users leave the voice channel.
- **Bundled FFmpeg**: Uses `imageio-ffmpeg` when system `ffmpeg` is not installed.

## scheduled to be live on: 25th December 2026


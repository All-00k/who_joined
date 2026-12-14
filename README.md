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

## Setup

### 1. Create a Discord Bot

1. Open the [Discord Developer Portal](https://discord.com/developers/applications) and click **New Application**.
2. Go to the **Bot** tab, click **Reset Token**, and copy your bot token.
3. Go to **OAuth2 -> URL Generator**:
   - Under **Scopes**, select `bot`.
   - Under **Bot Permissions**, select `View Channels`, `Connect`, and `Speak`.
4. Open the generated URL in your browser to invite the bot to your server.

### 2. Install Dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 3. Configure Environment Variables

Copy `.env.example` to `.env`:

```powershell
Copy-Item .env.example .env
```

Set your token in `.env`:

```env
DISCORD_TOKEN=your_discord_bot_token_here
ANNOUNCE_TEMPLATE={name}
TTS_LANG=en
AUTO_LEAVE=true
JOIN_SETTLE_SECONDS=1.2
PRIORITY_WINDOW_SECONDS=0.6
ANNOUNCE_TIMEOUT_SECONDS=3.5
```

### 4. Run the Bot

```powershell
.\.venv\Scripts\python.exe bot.py
```

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m unittest -v test_bot.py
```

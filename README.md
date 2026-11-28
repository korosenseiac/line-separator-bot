# 🎬 Telegram Video Line Separator Bot

A high-performance, aesthetic Telegram bot designed to automatically place sleek, premium line separations above and below video posts and forwarded videos in your Telegram groups.

```text
Videos are forwarded or uploaded to your group...
✦ ━━━━━━━━━━━━━━━━━━━━━━━━━━━━ ✦
[ Video 1 ]
✦ ━━━━━━━━━━━━━━━━━━━━━━━━━━━━ ✦
[ Video 2 ]
✦ ━━━━━━━━━━━━━━━━━━━━━━━━━━━━ ✦
```

---

## ✨ Features

- **🎯 Video-Only Targeting**: Only triggers on video uploads and forwards (`.mp4`, `.mkv`, `.mov`, round video notes, GIFs/animations, and video documents). Regular text and images are untouched.
- **✨ Intelligent Separator Flow**: Eliminates clumsy duplicate lines when multiple videos are posted consecutively. Only a single elegant separator appears between back-to-back videos.
- **📦 Album & Media Group Debounce**: If someone sends or forwards an album of 3 or 4 videos at once, they are cleanly grouped inside one top line and one bottom line.
- **🎨 Premium Preset Styles**: Choose between several curated aesthetic styles or define your own custom borders.
- **⚡ Zero Loss Quality**: Uses Telegram's instant `copy_message` API for MP4 videos—already-MP4 videos are not downloaded or re-compressed.
- **🎞️ Ultra-Fast Non-MP4 ➔ MP4 Remuxing**: Automatically converts forwarded/uploaded non-MP4 videos (`.mkv`, `.mov`, `.avi`, `.webm`, `.ts`, `.flv`, etc.) to streamable `.mp4` using lossless FFmpeg stream copy (`-c copy`) with zero compression—even 2 GB files convert in seconds using ~15–30 MB RAM on low-RAM VPS.
- **🚀 1-Click VPS Installer**: Automated bash script sets up Python, dependencies, and `systemd` background service in under 60 seconds.
- **🔄 Keep Running 24/7**: Configured as a Linux `systemd` service that keeps running even after you exit your SSH terminal, and auto-restarts on server reboot or crashes.
- **⚡ Automated CI/CD**: Push updates to GitHub, and GitHub Actions automatically updates and restarts the bot on your VPS with zero downtime.
- **🛡️ Flood-Control Safe**: When Telegram rate-limits a group (`429 Too Many Requests`) after a burst of forwards, the bot waits the exact requested time and retries, so separators never stop mid-batch.

---

## 🎨 Separator Styles Showcase

You can preview and change styles at any time inside Telegram using `/style <name>`:

| Style Name | Separator Preview |
| :--- | :--- |
| `luxury_gold` (Default) | `✦ ━━━━━━━━━━━━━━━━━━━━ ✦` |
| `minimal_sleek` | `━━━━━━━━━━━━━━━━━━━━━━━━━━━━` |
| `diamond_dots` | `◈ ════════════════════ ◈` |
| `modern_bar` | `▬▭▬▭▬▭▬▭▬▭▬▭▬▭▬▭▬▭▬▭▬▭▬` |
| `aesthetic_stars` | `⋆｡°✩ ━━━━━━━━━━━━━━━━━ ✩°｡⋆` |
| `glowing_neon` | `─── ･ ｡ﾟ☆: *.☽ .* :☆ﾟ. ───` |
| `clean_double` | `════════════════════════════` |
| `tribal_flair` | `─── ❖ ── ✦ ── ❖ ───` |
| `custom` | Defined by `CUSTOM_SEPARATOR_TOP` / `CUSTOM_SEPARATOR_BOTTOM` in `.env` |

---

## 🤖 Step 1: Telegram Setup

1. Open Telegram and search for [@BotFather](https://t.me/BotFather).
2. Send `/newbot` and follow the prompts to get your **Bot Token** (e.g. `123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ`).
3. Add your new bot to your Telegram Group.
4. **Grant Administrator Rights**:
   - Go to Group Settings ➔ Administrators ➔ Add Admin ➔ Select your bot.
   - Ensure **Delete Messages** and **Send Messages** permissions are enabled.
   *(Note: Delete Messages permission is required so the bot can cleanly place the top separator before the video).*

---

## ⚡ Step 2: 1-Click VPS Installation

Connect to your VPS via SSH and run the following command:

### If cloning from your GitHub repository:
```bash
git clone https://github.com/korosenseiac/line-separator-bot.git /opt/line-separator-bot
cd /opt/line-separator-bot
sudo bash install.sh
```

### What the installer does automatically:
1. Installs Python 3, pip, git, and virtual environment tools.
2. Creates the project environment at `/opt/line-separator-bot`.
3. Installs dependencies from `requirements.txt`.
4. Prompts you for your Telegram Bot Token and configures `.env`.
5. Creates, registers, and starts the `line-separator-bot` **systemd** service.
6. Verifies that the bot is running in the background.

---

## 🛠️ Managing the Bot on VPS

Because the bot runs as a **systemd service**, it stays running 24/7 even after you close your SSH terminal window.

```bash
# Check real-time live logs
sudo journalctl -u line-separator-bot -f

# Check service status
sudo systemctl status line-separator-bot

# Restart the bot
sudo systemctl restart line-separator-bot

# Stop the bot
sudo systemctl stop line-separator-bot

# Start the bot
sudo systemctl start line-separator-bot

# Edit configuration
nano /opt/line-separator-bot/.env
sudo systemctl restart line-separator-bot
```

---

## 🔄 Manual Bot Updates (If Not Using CI/CD)

If you have not configured GitHub Actions CI/CD yet, you have two quick ways to update the bot whenever you push new changes to GitHub:

### Option A: Directly inside Telegram (`/update`)
1. Add your Telegram user ID to `/opt/line-separator-bot/.env`:
   ```bash
   OWNER_ID=123456789
   ```
2. In your group or in private chat with the bot, simply type:
   ```text
   /update
   ```
3. The bot will automatically pull the latest changes from GitHub, update dependencies, report the latest commit, and reload itself!

### Option B: From VPS Terminal (`update-bot`)
Simply run this one command in your VPS terminal:
```bash
sudo update-bot
```
*(Or `sudo /opt/line-separator-bot/update.sh`)*

It automatically pulls git changes, updates dependencies, and restarts the service!

---

## 🚀 Step 3: Easy CI/CD (Auto-Deploy on Git Push)

Every time you push new code or styles to GitHub, GitHub Actions will automatically log in to your VPS, pull the latest changes, update dependencies, and restart the bot.

### How to set up CI/CD in 2 minutes:

1. Push this repository to your GitHub account:
   ```bash
   git init
   git add .
   git commit -m "feat: initial commit of video separator bot"
   git remote add origin https://github.com/<YOUR_USERNAME>/<YOUR_REPO>.git
   git branch -M main
   git push -u origin main
   ```

2. Generate an SSH key on your local computer or VPS (if you don't already have one):
   ```bash
   ssh-keygen -t ed25519 -C "github-actions-deploy"
   ```
   Add the public key (`~/.ssh/id_ed25519.pub`) to your VPS's `~/.ssh/authorized_keys`.

3. In your GitHub Repository:
   - Go to **Settings** ➔ **Secrets and variables** ➔ **Actions**.
   - Click **New repository secret** and add:
     - `VPS_HOST`: Your VPS IP address (e.g. `123.45.67.89`)
     - `VPS_USERNAME`: Your VPS username (e.g. `root` or `ubuntu`)
     - `VPS_SSH_KEY`: The contents of your private SSH key (`~/.ssh/id_ed25519`)
     - `VPS_PORT`: (Optional, defaults to `22` if omitted)

4. **That's it!** Whenever you run:
   ```bash
   git push origin main
   ```
   GitHub Actions will automatically update your bot on your VPS and restart it with zero downtime.

---

## ⚙️ Configuration Reference (`.env`)

| Variable | Default | Description |
| :--- | :--- | :--- |
| `BOT_TOKEN` | *Required* | Telegram bot token from @BotFather |
| `BOT_MODE` | `repost` | `repost` (deletes original & places top + bottom lines) or `append` (leaves original & only posts bottom line) |
| `SEPARATOR_STYLE` | `luxury_gold` | Active separator preset name |
| `CUSTOM_SEPARATOR_TOP` | `━━━...` | Top line if `SEPARATOR_STYLE=custom` |
| `CUSTOM_SEPARATOR_BOTTOM` | `━━━...` | Bottom line if `SEPARATOR_STYLE=custom` |
| `ALLOWED_CHAT_IDS` | *(empty)* | Optional comma-separated list of group chat IDs to restrict bot usage |
| `OWNER_ID` | *(empty)* | Telegram user ID authorized to run `/update` command |
| `ADMIN_USER_IDS` | *(empty)* | Additional Telegram user IDs authorized to run `/update` |
| `INCLUDE_ANIMATIONS` | `true` | Include GIFs and MP4 animations |
| `INCLUDE_VIDEO_DOCUMENTS`| `true` | Include video files sent as documents (.mp4, .mkv, etc.) |
| `INCLUDE_VIDEO_NOTES` | `true` | Include round video bubble notes |
| `MEDIA_GROUP_DEBOUNCE_SEC`| `1.2` | Seconds to wait to group multiple album videos together |
| `FLOOD_RETRY_MAX_ATTEMPTS` | `5` | How many times a call is retried after Telegram answers `429 Too Many Requests` |
| `FLOOD_RETRY_BUFFER_SEC` | `1.0` | Extra safety seconds added to Telegram's requested retry delay |
| `MAX_FLOOD_WAIT_SEC` | `120` | Give up (and fall back) instead of waiting longer than this for flood control |
| `PERMISSION_CACHE_TTL_SEC` | `300` | Seconds to cache the bot's "Delete Messages" permission per chat (`0` = always ask Telegram) |
| `MIN_SEND_INTERVAL_SEC` | `0` | Optional minimum delay between the bot's own messages in a chat (`0` = disabled) |
| `CONVERT_NON_MP4_TO_MP4` | `true` | Automatically convert non-MP4 videos (`.mkv`, `.mov`, `.avi`, `.webm`, `.ts`, etc.) to `.mp4` before reposting |
| `CONVERT_FORWARDED_ONLY` | `false` | If `true`, only convert forwarded non-MP4 videos (leave `false` to convert both forwards and uploads) |
| `CONVERSION_ALLOW_REENCODE` | `true` | Allow ultrafast low-RAM fallback re-encode only when the video codec cannot be remuxed (e.g. VP8/WMV) |
| `CONVERSION_MAX_CONCURRENT` | `1` | Max simultaneous FFmpeg conversions (keep `1` on low-RAM VPS to cap memory & disk usage) |
| `CONVERSION_FFMPEG_THREADS` | `2` | Thread limit for last-resort re-encode to keep RAM usage low |
| `CONVERSION_TIMEOUT_SEC` | `600` | Timeout in seconds per FFmpeg conversion |
| `CONVERSION_TEMP_DIR` | *(empty)* | Custom directory for temporary conversion files (defaults to OS temp dir) |
| `CONVERSION_MIN_FREE_MB` | `512` | Minimum free disk space required before converting (protects VPS disk) |
| `TELEGRAM_API_ID` | *(empty)* | Free API ID from [my.telegram.org](https://my.telegram.org) — enables built-in 2 GB MTProto transfer (no Docker) |
| `TELEGRAM_API_HASH` | *(empty)* | Free API Hash from [my.telegram.org](https://my.telegram.org) — enables built-in 2 GB MTProto transfer (no Docker) |
| `MTPROTO_SESSION_PATH` | `bot_mtproto` | Session filename for the optional built-in Telethon MTProto client |
| `BOT_API_BASE_URL` | *(empty)* | Custom / Local Telegram Bot API server URL (e.g. `http://127.0.0.1:8081`) for 2 GB file support |
| `BOT_API_LOCAL_MODE` | `false` | Enable zero-RAM local file paths when using a Local Telegram Bot API Server (up to 2 GB) |
| `TELEGRAM_MEDIA_TIMEOUT_SEC` | `600` | Timeout in seconds for large video downloads and uploads |
| `LOG_LEVEL` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |

---

## 🎞️ Converting Large Videos (Up to 2 GB) on a Low-RAM VPS

When a non-MP4 video arrives (including inside **Forum Topics**), the bot uses a **3-tier zero-compression strategy**:

1. **Pure Lossless Remux (`-c:v copy -c:a copy`)** — Used for H.264 / H.265 / MPEG-4 (`.avi` DivX/XviD) / VP9 / AV1 videos with AAC/MP3 audio. Copies packets directly into a `+faststart` MP4 container with **zero re-encoding**, **~15–30 MB RAM**, and converts a **2 GB file in ~5–15 seconds** on SSD.
2. **Lossless Video + Audio-Only AAC (`-c:v copy -c:a aac`)** — Used when the video stream is MP4-compatible but audio is Opus/Vorbis/AC3/DTS/PCM. Video is never re-encoded.
3. **Ultrafast Low-RAM Fallback (`libx264 -preset ultrafast`)** — Used only as a last resort for legacy codecs (VP8, WMV3, FLV1) that cannot be muxed into MP4, unless `CONVERSION_ALLOW_REENCODE=false`.

### Unlocking 2 GB Files

Telegram's public cloud Bot API (`api.telegram.org`) limits bots to **20 MB downloads** and **50 MB uploads** (larger non-MP4 files automatically fall back to normal reposting so nothing is ever lost). You have **two ways** to unlock **2 GB** videos:

#### Option 1 (Easiest for Low-RAM VPS — No Docker): Built-in MTProto (Telethon)
1. Get your free `API_ID` and `API_HASH` from [https://my.telegram.org](https://my.telegram.org) (API development tools).
2. Add them to `/opt/line-separator-bot/.env` and restart the bot:
   ```bash
   TELEGRAM_API_ID=12345678
   TELEGRAM_API_HASH=0123456789abcdef0123456789abcdef
   ```
3. The bot streams up to **2 GB** straight to/from disk using ~15–25 MB RAM.

#### Option 2 (Docker): Local Telegram Bot API Server
1. Uncomment the `telegram-bot-api` service in `docker-compose.yml` with your `TELEGRAM_API_ID` and `TELEGRAM_API_HASH`.
2. Set in `.env`:
   ```bash
   BOT_API_BASE_URL=http://127.0.0.1:8081
   BOT_API_LOCAL_MODE=true
   ```

---

## 💬 Bot In-Chat Commands

- `/start` - Displays bot info, current style preview, and instructions.
- `/help` - Displays command list and configuration tips.
- `/style` - Shows a live preview of all available separator styles.
- `/style <name>` - Switches the separator style for the current group (Group Admins only).
- `/status` - Diagnostic report showing whether the bot has required admin rights and is operational.
- `/update` - Pulls latest code from GitHub and reloads the bot service (Bot Owner only).

---

## 🩺 Troubleshooting

| Symptom | Cause & Fix |
| :--- | :--- |
| **The bot stops adding separators after ~10 forwarded videos** | Telegram rate-limited the group (`HTTP 429` / *Flood control exceeded*). The bot now waits the requested `RetryAfter` and retries instead of dropping the video, so a long burst keeps working. Tune it with `FLOOD_RETRY_MAX_ATTEMPTS`, `FLOOD_RETRY_BUFFER_SEC` and `MAX_FLOOD_WAIT_SEC`; if it still happens, spread the forwards out or set `MIN_SEND_INTERVAL_SEC` to slow the bot's own posting down. |
| **Only separator lines appear and the video disappears** | Fixed in this version. The bot used to delete the video *before* reposting it, so Telegram rejected the copy (`message to copy not found`) and the video was lost. It now reposts the video first and only then deletes the original. Update with `/update` or `sudo update-bot` and restart the service. |
| **A second copy of the video stays in the chat** | The bot could not delete the original message. Grant it the **Delete Messages** admin right; until then it automatically keeps the original and only adds a line below it. |
| **The bot adds only the bottom line** | Either `BOT_MODE=append` is set, or the bot is not an admin with **Delete Messages**. In this fallback the video is never deleted, so nothing is lost. |
| **A forwarded video cannot be reposted at all** | The source content is protected (*Restrict saving content*). Telegram blocks copying for everyone, so the bot keeps the original video and only adds the bottom line. |
| **The bot ignores videos completely** | Group **privacy mode** is still enabled. Send `/setprivacy` to [@BotFather](https://t.me/BotFather), select the bot and choose **Disable**, then re-add the bot to the group. |
| **Nothing happens at all** | Promote the bot to **Administrator** (Send Messages + Delete Messages) and check `BOT_MODE=repost` in `.env`, then `sudo systemctl restart line-separator-bot`. |

> 💡 `BOT_MODE=append` is the zero-risk mode: the original video is never deleted, the bot only adds a separator line below it.

---

## 🐳 Optional: Running with Docker

If you prefer Docker over systemd:

```bash
# Build and run container with restart: always
docker compose up -d --build

# View logs
docker compose logs -f

# Restart container
docker compose restart
```

---

## 📄 License
MIT License. Free to use, modify, and distribute.

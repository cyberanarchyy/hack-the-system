# Stream Community Discord Bot

A Discord bot for a streamer's community. One command (`/setup`) builds the whole server, and then the bot:

- **Announces when she goes live on Twitch** in `#going-live`, pinging everyone who opted in. When the stream ends, it updates the post to say so.
- **Posts Overwatch news** in `#overwatch-news` automatically.
- Lets members turn go-live pings on or off with **`/notify`**.

## What `/setup` creates

| Category | Channels | Who can see it |
|---|---|---|
| 📌 START HERE | welcome, rules, announcements, going-live, overwatch-news | Everyone (read-only; staff can post) |
| 💬 COMMUNITY | general, stream-chat, clips-and-highlights, memes, off-topic, 🔊 Hangout | Everyone |
| 🎮 GAMING | looking-for-group, viewer-games, 🔊 Overwatch 5-Stack, 🔊 Squad 1, 🔊 Squad 2, 🔊 Viewer Games | Everyone |
| 🛡️ MOD TEAM | mod-chat, mod-log, 🔊 Mod Room | Streamer + Mods |
| 🔒 BACKSTAGE | backstage-chat, stream-plans, 🔊 On Air, 🔊 Green Room | Streamer + Mods + Backstage role |

**Roles:** `Streamer` (her), `Mod`, `Backstage` (trusted friends/guests for the private section), `Live Pings` (members who want go-live pings).

It also posts and pins a starter welcome message and rules (edit or delete them freely). Running `/setup` again won't create duplicates; it adds anything missing and resets permissions on the bot's categories.

## Setup (about 15 minutes)

### 1. Create the Discord bot
1. Go to <https://discord.com/developers/applications> → **New Application** → name it.
2. **Bot** tab → **Reset Token** → copy it (this is `DISCORD_TOKEN`).
3. **OAuth2 → URL Generator**: tick `bot` and `applications.commands`, then under permissions tick **Administrator**. Open the URL and add the bot to the server.
4. In Discord: Settings → Advanced → turn on **Developer Mode**. Right-click the server icon → **Copy Server ID** (this is `GUILD_ID`).

### 2. Get Twitch keys
1. Go to <https://dev.twitch.tv/console/apps> → **Register Your Application**.
2. Any name, OAuth Redirect URL `http://localhost`, category **Chat Bot**.
3. Copy the **Client ID**, then **New Secret** for the **Client Secret**.

### 3. Run it
```bash
cd stream-discord
pip install -r requirements.txt
cp .env.example .env      # then fill in the values
python bot.py
```

### 4. In Discord
1. Type `/setup` (as the server owner/admin). Whoever runs it gets the `Streamer` role if nobody has it yet.
2. Give mods the `Mod` role and trusted friends `Backstage`.
3. Type `/testlive` to preview a go-live post (it doesn't ping anyone).
4. Drag the bot's own role to the **top** of the role list (Server Settings → Roles) so it can hand out roles.

## Keeping it online
The bot only works while `bot.py` is running. Options:
- A spare PC or Raspberry Pi that's always on.
- A cheap host such as Railway, Fly.io or a small VPS. Set the `.env` values as the host's environment variables and the start command to `python bot.py`.

`state.json` (created automatically) remembers which stream and news stories were already posted, so restarts don't double-post.

## Tips
- **Official Overwatch announcements:** in the official Overwatch Discord, find an announcement channel and click **Follow** → pick `#overwatch-news`. That works alongside the bot's news feed.
- **Different news sources:** set `NEWS_FEEDS` in `.env` to a comma-separated list of RSS feeds.
- Stream crashed and came back within 10 minutes? The bot re-posts without pinging everyone again.
- Channel names are set at the top of `bot.py` (`LAYOUT`) if you want to rename or add channels. Rename them in `bot.py` before running `/setup`, or the bot will create a second copy.

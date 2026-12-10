# Stream Community Discord Bot

A Discord bot for a streamer's community. One command (`/setup`) builds the whole server, and then the bot:

- **Announces when she goes live on Twitch** in the-summoning channel, pinging everyone who is 🕯️ Summoned. When the stream ends, it updates the post to say so.
- **Posts Overwatch news** in the overwatch-oracle channel automatically.
- Lets members turn go-live pings on or off with **`/notify`**, and ranks people up as they chat.

## What `/setup` creates (mythical theme)

| Category | Channels | Who can see it |
|---|---|---|
| 🏰 THE GATES | 🕯️ welcome-spirits, 📜 ancient-laws (rules), 📯 royal-decrees (announcements), 🔥 the-summoning (go-live), ⚔️ overwatch-oracle (news) | Everyone (read-only; staff can post) |
| 🌙 THE TAVERN | 🍺 tavern-hall, 🔮 stream-seance, 💎 legendary-clips, 🧪 cursed-memes, 🌫️ the-mists, 🔊 The Campfire | Everyone |
| ⚔️ THE ARENA | 🗺️ find-your-party, 🏆 trials-of-the-realm, 🔊 Overwatch Warband (5 max), 🔊 Dragons Lair, 🔊 Wolf Den, 🔊 The Colosseum | Everyone |
| 🦇 THE CRYPT | 🩸 vampire-council, 📖 book-of-sins (mod log), 🔊 The Coffin Room | Kindouji + Vampires |
| 🔮 THE INNER SANCTUM | 🌌 the-sanctum, 📝 spell-book, 🔊 The Ritual, 🔊 The Veil | Kindouji + Vampires + Coven |

Channel names use small-caps lettering (ᴛʜɪꜱ ꜱᴛʏʟᴇ), set by `sc()` in `bot.py`.

**Roles**
- 🐉 **Kindouji**: the streamer (name set by `STREAMER_NAME` in `.env`)
- 🧛 **Vampire**: mods
- 🔮 **Coven**: trusted friends allowed into the Inner Sanctum
- 🕯️ **Summoned**: pinged when she goes live (members toggle it with `/notify`)

**Chat ranks.** Everyone starts as 👻 **Spirit** and levels up by chatting. A message counts at most once a minute, so spam doesn't help.

| Rank | Messages |
|---|---|
| 👻 Spirit | 0 |
| 🧚 Fae | 15 |
| 🐺 Werewolf | 60 |
| 🧙 Sorcerer | 180 |
| 🔥 Phoenix | 450 |
| 🌌 Ancient | 1000 |

The bot announces each rank-up in the channel where it happened. `/rank` shows progress and `/leaderboard` the top 10. Thresholds live in `RANKS` in `bot.py`.

Newcomers get 👻 Spirit on their first message. To give it the moment they join, turn on **Server Members Intent** (Developer Portal → Bot) and set `MEMBERS_INTENT=1` in `.env`.

**Self-roles.** New members pick these on Discord's join screen, and anyone can change them later under **Channels & Roles** at the top of the channel list:
- On the join screen: 🕯️ Summoned (go-live pings), age, region, favourite games
- Under Channels & Roles only: pronouns, platform, Overwatch role, extras (Viewer Games pings, Artist, Clipper)

They're defined in `SELF_ROLE_PROMPTS` in `bot.py`. Discord allows only 4 questions on the join screen (`ONBOARDING_QUESTIONS`). `setup_onboarding.py <server id>` creates the roles and sets up Onboarding. It also turns on Community mode, which Onboarding needs: the rules channel is set, Discord's updates go to the mod channel, and members need a verified email. This all works without the bot running.

`setup_server.py` builds or updates the same layout over Discord's REST API without running the bot: `DISCORD_TOKEN=... python setup_server.py <server id>`. It renames a server built with the earlier plain names rather than duplicating it.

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
1. Type `/setup` (as the server owner/admin). Whoever runs it gets the 🐉 streamer role if nobody has it yet.
2. Give her the 🐉 Kindouji role, mods 🧛 Vampire and trusted friends 🔮 Coven.
3. Type `/testlive` to preview a go-live post (it doesn't ping anyone).
4. Drag the bot's own role to the **top** of the role list (Server Settings → Roles) so it can hand out roles.

## Keeping it online
The bot only works while `bot.py` is running. Options:
- A spare PC or Raspberry Pi that's always on.
- A cheap host such as Railway, Fly.io or a small VPS. Set the `.env` values as the host's environment variables and the start command to `python bot.py`.

`state.json` (created automatically) remembers which stream and news stories were already posted, so restarts don't double-post.

## Tips
- **Official Overwatch announcements:** in the official Overwatch Discord, find an announcement channel and click **Follow** → pick the overwatch-oracle channel. That works alongside the bot's news feed.
- **Different news sources:** set `NEWS_FEEDS` in `.env` to a comma-separated list of RSS feeds.
- Stream crashed and came back within 10 minutes? The bot re-posts without pinging everyone again.
- Channel names are set at the top of `bot.py` (`LAYOUT`) if you want to rename or add channels. Rename them in `bot.py` before running `/setup`, or the bot will create a second copy.

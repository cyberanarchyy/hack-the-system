#!/usr/bin/env python3
"""
Stream community Discord bot.

  /setup    builds the whole server: roles, categories, channels, permissions
  /notify   lets members toggle the "Summoned" role for go-live pings
  /rank     shows your chat rank; /leaderboard shows the most active members
  /testlive posts a sample go-live announcement (admins only)

Chat ranks: newcomers are Spirits; chatting levels them up (Fae, Werewolf, Sorcerer, Phoenix, Ancient).

Background jobs:
  * checks Twitch every minute and announces in the-summoning channel when the stream starts,
    then marks the post as ended when the stream goes offline
  * checks Overwatch news feeds every 15 minutes and posts new stories in #overwatch-news
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp
import discord
import feedparser
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))
log = logging.getLogger("stream-bot")

# ── Config (.env) ─────────────────────────────────────────────────────────────

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "")
GUILD_ID = int(os.getenv("GUILD_ID", "0") or 0)
TWITCH_CLIENT_ID = os.getenv("TWITCH_CLIENT_ID", "")
TWITCH_CLIENT_SECRET = os.getenv("TWITCH_CLIENT_SECRET", "")
TWITCH_USERNAME = os.getenv("TWITCH_USERNAME", "").strip().lower()
LIVE_CHECK_SECONDS = int(os.getenv("LIVE_CHECK_SECONDS", "60"))
NEWS_CHECK_MINUTES = int(os.getenv("NEWS_CHECK_MINUTES", "15"))
# Set to 1 after turning on "Server Members Intent" in the Developer Portal (Bot tab):
# newcomers then become Spirits the moment they join, instead of on their first message.
MEMBERS_INTENT = os.getenv("MEMBERS_INTENT", "0") == "1"
NEWS_FEEDS = [
    u.strip()
    for u in os.getenv(
        "NEWS_FEEDS",
        "https://news.google.com/rss/search?q=%22Overwatch%22+Blizzard&hl=en-US&gl=US&ceid=US:en",
    ).split(",")
    if u.strip()
]
STATE_FILE = Path(os.getenv("STATE_FILE", Path(__file__).with_name("state.json")))

# ── Server layout ─────────────────────────────────────────────────────────────
# Names are what the bot looks for, so re-running /setup updates rather than duplicates.

_SMALL_CAPS = str.maketrans("abcdefghijklmnopqrstuvwxyz", "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ")


def sc(text: str) -> str:
    """Fancy small-caps lettering for channel names (ᴛʜɪꜱ ʟᴏᴏᴋꜱ ʟɪᴋᴇ ᴛʜɪꜱ)."""
    return text.lower().translate(_SMALL_CAPS)


STREAMER_NAME = os.getenv("STREAMER_NAME", "Kindouji")
ROLE_STREAMER = f"🐉 {STREAMER_NAME}"
ROLE_MOD = "🧛 Vampire"
ROLE_BACKSTAGE = "🔮 Coven"
ROLE_LIVE_PINGS = "🕯️ Summoned"

# Chat ranks: (role name, messages needed, colour). Everyone starts as a Spirit.
# Messages only count once a minute per person, so spamming doesn't level you up.
RANKS = [
    ("👻 Spirit", 0, 0xB9C4D0),
    ("🧚 Fae", 15, 0x7DF9C1),
    ("🐺 Werewolf", 60, 0x9B7653),
    ("🧙 Sorcerer", 180, 0x5B8CFF),
    ("🔥 Phoenix", 450, 0xFF7A1A),
    ("🌌 Ancient", 1000, 0xC77DFF),
]
RANK_NAMES = [r[0] for r in RANKS]
RANK_LINES = [
    "",
    "Tiny wings, big mischief 🧚",
    "The moon answers your howl 🌕",
    "Arcane power flows through you 🪄",
    "Reborn in flame. The realm feels your heat 🔥",
    "You are older than the stars themselves 🌌",
]


def rank_index(xp: int) -> int:
    return max(i for i, (_, need, _) in enumerate(RANKS) if xp >= need)
XP_COOLDOWN_SECONDS = 60

CH_WELCOME = "🕯️┃" + sc("welcome-spirits")
CH_RULES = "📜┃" + sc("ancient-laws")
CH_ANNOUNCE = "📯┃" + sc("royal-decrees")
CH_LIVE = "🔥┃" + sc("the-summoning")
CH_NEWS = "⚔️┃" + sc("overwatch-oracle")
CH_MOD_LOG = "📖┃" + sc("book-of-sins")
CH_BACKSTAGE = "🌌┃" + sc("the-sanctum")


@dataclass
class Chan:
    name: str
    kind: str = "text"  # "text" or "voice"
    topic: str = ""
    slowmode: int = 0
    user_limit: int = 0


@dataclass
class Cat:
    name: str
    access: str  # "public", "read_only", "mods", "backstage"
    channels: list[Chan] = field(default_factory=list)


LAYOUT = [
    Cat("🏰 THE GATES", "read_only", [
        Chan(CH_WELCOME, topic="✨ Welcome, wandering spirit. Your journey begins here."),
        Chan(CH_RULES, topic="📜 The ancient laws of the realm. Read before you speak."),
        Chan(CH_ANNOUNCE, topic=f"📯 Decrees from {STREAMER_NAME}: stream schedule and realm news."),
        Chan(CH_LIVE, topic="🔥 The summoning circle lights up when she goes live. Type /notify to be Summoned."),
        Chan(CH_NEWS, topic="⚔️ Visions from the Oracle: Overwatch patches, events and news."),
    ]),
    Cat("🌙 THE TAVERN", "public", [
        Chan("🍺┃" + sc("tavern-hall"), topic="🍺 Pull up a stool, traveller. General chat."),
        Chan("🔮┃" + sc("stream-seance"), topic="🔮 Commune with fellow spirits during the stream.", slowmode=3),
        Chan("💎┃" + sc("legendary-clips"), topic="💎 Treasures from the stream. Share your best clips."),
        Chan("🧪┃" + sc("cursed-memes"), topic="🧪 Brewed with questionable magic."),
        Chan("🌫️┃" + sc("the-mists"), topic="🌫️ Off-topic wanderings."),
        Chan("🔥 " + sc("The Campfire"), kind="voice"),
    ]),
    Cat("⚔️ THE ARENA", "public", [
        Chan("🗺️┃" + sc("find-your-party"),
             topic="🗺️ Seek companions: post your platform, rank, role and quest."),
        Chan("🏆┃" + sc("trials-of-the-realm"), topic="🏆 Viewer games, tournaments and sign-ups."),
        Chan("⚔️ " + sc("Overwatch Warband"), kind="voice", user_limit=5),
        Chan("🐉 " + sc("Dragons Lair"), kind="voice"),
        Chan("🐺 " + sc("Wolf Den"), kind="voice"),
        Chan("🏆 " + sc("The Colosseum"), kind="voice"),
    ]),
    Cat("🦇 THE CRYPT", "mods", [
        Chan("🩸┃" + sc("vampire-council"), topic="🩸 Where the Vampires convene. Mods only."),
        Chan(CH_MOD_LOG, topic="📖 Record of warnings, timeouts and banishments."),
        Chan("⚰️ " + sc("The Coffin Room"), kind="voice"),
    ]),
    Cat("🔮 THE INNER SANCTUM", "backstage", [
        Chan(CH_BACKSTAGE, topic=f"🌌 {STREAMER_NAME}, her Vampires and the Coven. The bot whispers here when she goes live."),
        Chan("📝┃" + sc("spell-book"), topic="📝 Stream plans, ideas and rituals to come."),
        Chan("🌕 " + sc("The Ritual"), kind="voice"),
        Chan("🌑 " + sc("The Veil"), kind="voice"),
    ]),
]

WELCOME_TEXT = (
    "# ✨ Welcome to the realm, wandering spirit ✨\n"
    "You arrive as a **👻 Spirit**. Chat in the Tavern and your power grows:\n"
    "👻 Spirit → 🧚 Fae → 🐺 Werewolf → 🧙 Sorcerer → 🔥 Phoenix → 🌌 Ancient\n\n"
    f"🔥 Want to be **Summoned** when {STREAMER_NAME} goes live? Type `/notify`\n"
    "🎭 Show off your age, realm, games, pronouns and platform: tap **Channels & Roles** at the top of the channel list\n"
    "📜 Read the ancient laws before you speak\n"
    "⚔️ Find a party for Overwatch and more in **THE ARENA**\n"
    "🧛 The **Vampires** keep the peace. Ask them if you need help\n"
    "📊 Check your power with `/rank`, and see the mightiest with `/leaderboard`"
)
RULES_TEXT = (
    "# 📜 The Ancient Laws\n"
    "**I.** Be kind to all creatures. No harassment, hate speech or slurs.\n"
    "**II.** No spam, self-promotion or unsummoned DMs.\n"
    f"**III.** No backseating or spoilers in the séance unless {STREAMER_NAME} asks.\n"
    "**IV.** Keep the realm SFW.\n"
    "**V.** Never reveal another soul's personal information.\n"
    "**VI.** The 🧛 Vampires have the final word. Break the laws and face banishment.\n"
)

# Self-roles members pick when they join (Discord Onboarding) and can change any time under
# "Channels & Roles". Each prompt: (title, single choice?, [(emoji, role name, description)]).
# Roles named with ROLE_LIVE_PINGS reuse that role, so picking it = /notify.
# Discord shows at most ONBOARDING_QUESTIONS on the join screen; the rest are under "Channels & Roles".
ONBOARDING_QUESTIONS = 4
SELF_ROLE_PROMPTS = [
    (f"🕯️ Be Summoned when {STREAMER_NAME} goes live?", False, [
        ("🕯️", ROLE_LIVE_PINGS, "Get pinged the moment the stream starts"),
    ]),
    ("🎂 How many moons have you seen?", True, [
        ("🌱", "Under 18", ""),
        ("🌿", "18–24", ""),
        ("🌳", "25–34", ""),
        ("🌲", "35+", ""),
    ]),
    ("🌍 Which realm do you hail from?", True, [
        ("🗽", "North America", ""),
        ("🌴", "South America", ""),
        ("🏰", "Europe", ""),
        ("🦁", "Africa", ""),
        ("🏯", "Asia", ""),
        ("🕌", "Middle East", ""),
        ("🦘", "Oceania", ""),
    ]),
    ("⚔️ Favourite quests (games)", False, [
        ("🎯", "Overwatch", ""),
        ("🦸", "Marvel Rivals", ""),
        ("🔫", "Valorant", ""),
        ("🪂", "Fortnite", ""),
        ("🏹", "Apex Legends", ""),
        ("💥", "Call of Duty", ""),
        ("⛏️", "Minecraft", ""),
        ("🧱", "Roblox", ""),
        ("🚗", "GTA", ""),
        ("🧙", "League of Legends", ""),
        ("👻", "Horror Games", ""),
        ("🌸", "Cozy Games", ""),
    ]),
    ("💬 Your pronouns", False, [
        ("💜", "she/her", ""),
        ("💙", "he/him", ""),
        ("💛", "they/them", ""),
        ("🤍", "any pronouns", ""),
        ("❔", "ask my pronouns", ""),
    ]),
    ("🎮 Where do you do battle?", False, [
        ("🖥️", "PC", ""),
        ("🎮", "PlayStation", ""),
        ("💚", "Xbox", ""),
        ("🍄", "Nintendo Switch", ""),
        ("📱", "Mobile", ""),
    ]),
    ("🦸 Your Overwatch role", False, [
        ("🛡️", "Tank", ""),
        ("⚔️", "Damage", ""),
        ("💉", "Support", ""),
        ("🔄", "Flex", ""),
    ]),
    ("🎉 Join in on…", False, [
        ("🏆", "Viewer Games", "Get pinged for community game nights"),
        ("🎨", "Artist", "You make fan art, emotes or edits"),
        ("🎬", "Clipper", "You clip the best stream moments"),
    ]),
]

# ── State (survives restarts so nothing is posted twice) ─────────────────────


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state: dict) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(STATE_FILE)


# ── Twitch ────────────────────────────────────────────────────────────────────


class Twitch:
    def __init__(self, session: aiohttp.ClientSession):
        self.session = session
        self.token: str | None = None
        self.token_expires = 0.0

    @property
    def configured(self) -> bool:
        return bool(TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET and TWITCH_USERNAME)

    async def _auth(self) -> None:
        async with self.session.post(
            "https://id.twitch.tv/oauth2/token",
            params={
                "client_id": TWITCH_CLIENT_ID,
                "client_secret": TWITCH_CLIENT_SECRET,
                "grant_type": "client_credentials",
            },
        ) as r:
            r.raise_for_status()
            data = await r.json()
        self.token = data["access_token"]
        self.token_expires = time.time() + data.get("expires_in", 3600) - 300

    async def _get(self, path: str, **params) -> list[dict]:
        for attempt in range(2):
            if not self.token or time.time() > self.token_expires:
                await self._auth()
            async with self.session.get(
                f"https://api.twitch.tv/helix/{path}",
                params=params,
                headers={"Client-ID": TWITCH_CLIENT_ID, "Authorization": f"Bearer {self.token}"},
            ) as r:
                if r.status == 401 and attempt == 0:
                    self.token = None
                    continue
                r.raise_for_status()
                return (await r.json()).get("data", [])
        return []

    async def get_stream(self) -> dict | None:
        data = await self._get("streams", user_login=TWITCH_USERNAME)
        return data[0] if data else None

    async def get_avatar(self) -> str | None:
        data = await self._get("users", login=TWITCH_USERNAME)
        return data[0].get("profile_image_url") if data else None


def live_embed(stream: dict, avatar: str | None) -> discord.Embed:
    login = stream.get("user_login", TWITCH_USERNAME)
    url = f"https://twitch.tv/{login}"
    embed = discord.Embed(
        title=stream.get("title") or "Live now!",
        url=url,
        color=0xFF5A1F,
        description=f"🔥 The summoning circle is lit! **{stream.get('user_name', login)}** has risen. Gather, spirits ✨",
    )
    embed.set_author(name=f"🐉 {stream.get('user_name', login)} is LIVE", url=url, icon_url=avatar)
    if stream.get("game_name"):
        embed.add_field(name="⚔️ Quest", value=stream["game_name"], inline=True)
    embed.add_field(name="🔮 Portal", value=f"[twitch.tv/{login}]({url})", inline=True)
    thumb = stream.get("thumbnail_url", "")
    if thumb:
        # cache-buster so Discord shows a fresh preview each stream
        embed.set_image(url=thumb.replace("{width}", "1280").replace("{height}", "720") + f"?t={int(time.time())}")
    if avatar:
        embed.set_thumbnail(url=avatar)
    embed.set_footer(text="🕯️ Type /notify to be Summoned next time")
    return embed


def watch_button(login: str) -> discord.ui.View:
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label="Enter the portal", url=f"https://twitch.tv/{login}", emoji="🔥"))
    return view


# ── Bot ───────────────────────────────────────────────────────────────────────


class StreamBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = MEMBERS_INTENT
        super().__init__(command_prefix=commands.when_mentioned, intents=intents)
        self.state = load_state()
        self.xp_cooldown: dict[int, float] = {}
        self.http_session: aiohttp.ClientSession | None = None
        self.twitch: Twitch | None = None

    async def setup_hook(self) -> None:
        self.http_session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=20),
            headers={"User-Agent": "stream-community-discord-bot/1.0"},
        )
        self.twitch = Twitch(self.http_session)
        if GUILD_ID:
            guild = discord.Object(id=GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()
        if self.twitch.configured:
            self.live_loop.change_interval(seconds=LIVE_CHECK_SECONDS)
            self.live_loop.start()
        else:
            log.warning("Twitch settings missing: go-live announcements are off.")
        if NEWS_FEEDS:
            self.news_loop.change_interval(minutes=NEWS_CHECK_MINUTES)
            self.news_loop.start()

    async def close(self) -> None:
        if self.http_session:
            await self.http_session.close()
        await super().close()

    def guild(self) -> discord.Guild | None:
        return self.get_guild(GUILD_ID) if GUILD_ID else (self.guilds[0] if self.guilds else None)

    @staticmethod
    def channel(guild: discord.Guild, name: str) -> discord.TextChannel | None:
        return discord.utils.get(guild.text_channels, name=name)

    # ── Go-live announcements ────────────────────────────────────────────────

    @tasks.loop(seconds=60)
    async def live_loop(self) -> None:
        guild = self.guild()
        if not guild or not self.twitch:
            return
        try:
            stream = await self.twitch.get_stream()
        except Exception as e:  # network blips shouldn't kill the loop
            log.warning("Twitch check failed: %s", e)
            return

        live = self.state.setdefault("live", {})
        if stream and stream["id"] != live.get("stream_id"):
            await self.announce_live(guild, stream)
        elif not stream and live.get("stream_id") and not live.get("ended"):
            await self.mark_offline(guild)

    @live_loop.before_loop
    async def _before_live(self) -> None:
        await self.wait_until_ready()

    async def announce_live(self, guild: discord.Guild, stream: dict, test: bool = False) -> None:
        ch = self.channel(guild, CH_LIVE)
        if not ch:
            log.warning("No %s channel; run /setup.", CH_LIVE)
            return
        avatar = None
        try:
            avatar = await self.twitch.get_avatar() if self.twitch and self.twitch.configured else None
        except Exception:
            pass
        role = discord.utils.get(guild.roles, name=ROLE_LIVE_PINGS)
        name = stream.get("user_name", TWITCH_USERNAME)
        # If the stream dropped and came back within 10 minutes, announce again without re-pinging everyone.
        recently_ended = time.time() - self.state.get("live", {}).get("ended_at", 0) < 600
        ping = f"{role.mention} " if role and not test and not recently_ended else ""
        msg = await ch.send(
            content=f"{ping}🔥 **The summoning has begun! {name} is live!**" + (" *(test)*" if test else ""),
            embed=live_embed(stream, avatar),
            view=watch_button(stream.get("user_login", TWITCH_USERNAME)),
            allowed_mentions=discord.AllowedMentions(roles=True),
        )
        if test:
            return
        self.state["live"] = {"stream_id": stream["id"], "channel_id": ch.id, "message_id": msg.id, "ended": False}
        save_state(self.state)
        backstage = self.channel(guild, CH_BACKSTAGE)
        if backstage:
            await backstage.send(f"🌕 **The ritual has begun!** On air: *{stream.get('title', '')}*. Good luck, {STREAMER_NAME} 🐉")

    async def mark_offline(self, guild: discord.Guild) -> None:
        live = self.state["live"]
        live["ended"] = True
        live["ended_at"] = time.time()
        save_state(self.state)
        ch = guild.get_channel(live.get("channel_id", 0))
        if not isinstance(ch, discord.TextChannel):
            return
        try:
            msg = await ch.fetch_message(live["message_id"])
        except discord.HTTPException:
            return
        if msg.embeds:
            embed = msg.embeds[0]
            embed.color = 0x4F545C
            embed.description = "🌑 The portal has closed. Thank you for answering the summons, spirits ✨"
            embed.set_footer(text="🕯️ Type /notify to be Summoned next time")
            await msg.edit(content="🌑 The summoning has ended. Until next time…", embed=embed)

    # ── Overwatch news ───────────────────────────────────────────────────────

    @tasks.loop(minutes=15)
    async def news_loop(self) -> None:
        guild = self.guild()
        ch = self.channel(guild, CH_NEWS) if guild else None
        if not ch or not self.http_session:
            return
        seen: list[str] = self.state.setdefault("news_seen", [])
        first_run = not self.state.get("news_seeded")
        fresh = []
        for url in NEWS_FEEDS:
            try:
                async with self.http_session.get(url) as r:
                    r.raise_for_status()
                    feed = feedparser.parse(await r.read())
            except Exception as e:
                log.warning("News feed failed (%s): %s", url, e)
                continue
            for entry in feed.entries[:20]:
                key = entry.get("id") or entry.get("link")
                if key and key not in seen:
                    seen.append(key)
                    fresh.append((feed, entry))
        self.state["news_seen"] = seen[-1000:]
        self.state["news_seeded"] = True
        save_state(self.state)
        if first_run:
            return  # don't flood the channel with old stories the first time
        for feed, entry in reversed(fresh[:5]):  # oldest first, cap per check
            embed = discord.Embed(
                title=("⚔️ " + entry.get("title", "Overwatch news"))[:256],
                url=entry.get("link"),
                color=0xF99E1A,
            )
            source = entry.get("source", {}).get("title") or feed.feed.get("title", "")
            if source:
                embed.set_footer(text=source[:2048])
            await ch.send(content="🔮 **A vision from the Oracle…**", embed=embed)

    @news_loop.before_loop
    async def _before_news(self) -> None:
        await self.wait_until_ready()

    # ── Chat ranks ───────────────────────────────────────────────────────────

    async def on_member_join(self, member: discord.Member) -> None:
        if not member.bot:
            await self.sync_rank(member, announce_in=None)

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not isinstance(message.author, discord.Member):
            return
        if GUILD_ID and message.guild.id != GUILD_ID:
            return
        uid = message.author.id
        now = time.time()
        if now - self.xp_cooldown.get(uid, 0) >= XP_COOLDOWN_SECONDS:
            self.xp_cooldown[uid] = now
            xp = self.state.setdefault("xp", {})
            xp[str(uid)] = xp.get(str(uid), 0) + 1
            save_state(self.state)
        await self.sync_rank(message.author, announce_in=message.channel)

    def xp_of(self, user_id: int) -> int:
        return self.state.get("xp", {}).get(str(user_id), 0)

    async def sync_rank(self, member: discord.Member, announce_in) -> None:
        """Make sure the member holds exactly the rank role their activity has earned."""
        level = rank_index(self.xp_of(member.id))
        want = discord.utils.get(member.guild.roles, name=RANKS[level][0])
        if want is None:
            return  # ranks not set up yet
        old = [r for r in member.roles if r.name in RANK_NAMES and r != want]
        if want in member.roles and not old:
            return
        try:
            if want not in member.roles:
                await member.add_roles(want, reason="Chat rank")
            if old:
                await member.remove_roles(*old, reason="Chat rank")
        except discord.HTTPException as e:
            log.warning("Couldn't update rank for %s: %s", member, e)
            return
        had_lower = any(RANK_NAMES.index(r.name) < level for r in old)
        if announce_in is not None and level > 0 and had_lower:
            await announce_in.send(
                f"✨ {member.mention} has ascended to **{RANKS[level][0]}**! {RANK_LINES[level]}",
                allowed_mentions=discord.AllowedMentions(users=True),
            )


bot = StreamBot()

# ── /setup ────────────────────────────────────────────────────────────────────


async def ensure_role(guild: discord.Guild, name: str, **kwargs) -> discord.Role:
    role = discord.utils.get(guild.roles, name=name)
    if role is None:
        role = await guild.create_role(name=name, reason="Server setup", **kwargs)
    return role


def overwrites_for(access: str, roles: dict[str, discord.Role], guild: discord.Guild):
    everyone = guild.default_role
    me = guild.me
    staff = {roles[ROLE_STREAMER], roles[ROLE_MOD]}
    o: dict = {me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True,
                                               manage_messages=True, mention_everyone=True)}
    if access == "read_only":
        o[everyone] = discord.PermissionOverwrite(send_messages=False, add_reactions=True,
                                                  create_public_threads=False, create_private_threads=False)
        for r in staff:
            o[r] = discord.PermissionOverwrite(send_messages=True, mention_everyone=True)
    elif access == "mods":
        o[everyone] = discord.PermissionOverwrite(view_channel=False)
        for r in staff:
            o[r] = discord.PermissionOverwrite(view_channel=True, connect=True)
    elif access == "backstage":
        o[everyone] = discord.PermissionOverwrite(view_channel=False)
        for r in staff | {roles[ROLE_BACKSTAGE]}:
            o[r] = discord.PermissionOverwrite(view_channel=True, connect=True)
    return o


async def post_once(ch: discord.TextChannel, text: str) -> None:
    async for _ in ch.history(limit=1):
        return  # channel already has messages: leave them alone
    msg = await ch.send(text)
    try:
        await msg.pin()
    except discord.HTTPException:
        pass


@bot.tree.command(description="Build (or repair) the server's roles, channels and permissions.")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def setup(interaction: discord.Interaction):
    guild = interaction.guild
    await interaction.response.defer(ephemeral=True, thinking=True)

    mod_perms = discord.Permissions(kick_members=True, ban_members=True, moderate_members=True,
                                    manage_messages=True, manage_nicknames=True, mute_members=True,
                                    move_members=True, deafen_members=True, view_audit_log=True)
    streamer_perms = discord.Permissions(mod_perms.value)
    # The streamer runs her own server: icon, banner, name, emojis/stickers, events, webhooks, insights.
    streamer_perms.update(manage_guild=True, manage_expressions=True, create_expressions=True,
                          manage_webhooks=True, manage_threads=True, create_events=True, view_guild_insights=True)
    streamer_perms.update(manage_channels=True, manage_roles=True, manage_events=True, mention_everyone=True,
                          priority_speaker=True)
    roles = {
        ROLE_STREAMER: await ensure_role(guild, ROLE_STREAMER, permissions=streamer_perms,
                                         colour=discord.Colour(0xFFD700), hoist=True),
        ROLE_MOD: await ensure_role(guild, ROLE_MOD, permissions=mod_perms,
                                    colour=discord.Colour(0xB3001B), hoist=True),
        ROLE_BACKSTAGE: await ensure_role(guild, ROLE_BACKSTAGE, colour=discord.Colour(0x8A2BE2), hoist=True),
        ROLE_LIVE_PINGS: await ensure_role(guild, ROLE_LIVE_PINGS, mentionable=False),
    }
    rank_roles = [await ensure_role(guild, name, colour=discord.Colour(colour), hoist=need > 0)
                  for name, need, colour in RANKS]
    # Order: streamer, Vampire, Coven, ranks (highest first), Summoned, all under the bot's own role.
    order = [roles[ROLE_STREAMER], roles[ROLE_MOD], roles[ROLE_BACKSTAGE], *reversed(rank_roles),
             roles[ROLE_LIVE_PINGS]]
    top = guild.me.top_role.position
    try:
        for _ in range(2):  # Discord sometimes misapplies a bulk reorder on the first pass
            await guild.edit_role_positions({r: max(1, top - 1 - i) for i, r in enumerate(order)})
    except discord.HTTPException as e:
        log.warning("Couldn't order roles: %s", e)

    created = []
    for cat_def in LAYOUT:
        ow = overwrites_for(cat_def.access, roles, guild)
        cat = discord.utils.get(guild.categories, name=cat_def.name)
        if cat is None:
            cat = await guild.create_category(cat_def.name, overwrites=ow, reason="Server setup")
        else:
            await cat.edit(overwrites=ow, reason="Server setup")
        for c in cat_def.channels:
            pool = cat.text_channels if c.kind == "text" else cat.voice_channels
            ch = discord.utils.get(pool, name=c.name)
            if ch is None:
                if c.kind == "text":
                    ch = await cat.create_text_channel(c.name, topic=c.topic or None,
                                                       slowmode_delay=c.slowmode, reason="Server setup")
                else:
                    ch = await cat.create_voice_channel(c.name, user_limit=c.user_limit, reason="Server setup")
                created.append(ch.mention)
            else:
                await ch.edit(sync_permissions=True, reason="Server setup")

    welcome = bot.channel(guild, CH_WELCOME)
    rules = bot.channel(guild, CH_RULES)
    if welcome:
        await post_once(welcome, WELCOME_TEXT)
    if rules:
        await post_once(rules, RULES_TEXT)

    # Give whoever ran /setup the streamer role if nobody has it yet.
    member = interaction.user
    if isinstance(member, discord.Member) and not roles[ROLE_STREAMER].members:
        try:
            await member.add_roles(roles[ROLE_STREAMER], reason="Server setup")
        except discord.HTTPException:
            pass

    summary = f"✅ Server is set up. Created {len(created)} channel(s)." if created else \
        "✅ Everything already existed. Permissions refreshed."
    summary += (f"\n\nNext: give mods the **{ROLE_MOD}** role and trusted friends **{ROLE_BACKSTAGE}** "
                f"(Server Settings → Members). Members get **{ROLE_LIVE_PINGS}** with `/notify`. "
                f"Everyone starts as **{RANKS[0][0]}** and ranks up by chatting.")
    await interaction.followup.send(summary, ephemeral=True)


@bot.tree.command(description="Turn go-live pings on or off for yourself.")
@app_commands.guild_only()
async def notify(interaction: discord.Interaction):
    role = discord.utils.get(interaction.guild.roles, name=ROLE_LIVE_PINGS)
    if role is None:
        await interaction.response.send_message("The realm isn't ready yet. Ask an admin to run /setup.", ephemeral=True)
        return
    member = interaction.user
    if role in member.roles:
        await member.remove_roles(role, reason="/notify")
        await interaction.response.send_message("🔕 The summoning circle will no longer call you.", ephemeral=True)
    else:
        await member.add_roles(role, reason="/notify")
        await interaction.response.send_message(f"🕯️ You are now **Summoned**. You'll be called when {STREAMER_NAME} goes live!", ephemeral=True)


@bot.tree.command(description="See your chat rank and how close you are to the next one.")
@app_commands.guild_only()
async def rank(interaction: discord.Interaction, member: discord.Member | None = None):
    member = member or interaction.user
    xp = bot.xp_of(member.id)
    level = rank_index(xp)
    name = RANKS[level][0]
    embed = discord.Embed(title=f"{name}", color=RANKS[level][2],
                          description=f"{member.mention} has chatted **{xp}** times in the realm.")
    if level + 1 < len(RANKS):
        nxt, need, _ = RANKS[level + 1]
        cur = RANKS[level][1]
        filled = int(10 * (xp - cur) / max(1, need - cur))
        embed.add_field(name=f"Next: {nxt}", value=f"{'🟪' * filled}{'⬛' * (10 - filled)}  {xp}/{need}")
    else:
        embed.add_field(name="Max rank", value="Nothing in the realm is older than you 🌌")
    embed.set_thumbnail(url=member.display_avatar.url)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(description="The most powerful beings in the realm.")
@app_commands.guild_only()
async def leaderboard(interaction: discord.Interaction):
    xp = sorted(bot.state.get("xp", {}).items(), key=lambda kv: kv[1], reverse=True)[:10]
    if not xp:
        await interaction.response.send_message("The realm is quiet… nobody has chatted yet 👻")
        return
    medals = ["🥇", "🥈", "🥉"] + ["✨"] * 7
    lines = [f"{medals[i]} <@{uid}> · {RANKS[rank_index(n)][0]} · {n}" for i, (uid, n) in enumerate(xp)]
    embed = discord.Embed(title="🏆 Legends of the Realm", description="\n".join(lines), color=0xC77DFF)
    await interaction.response.send_message(embed=embed, allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(description="Post a sample go-live announcement (no ping).")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def testlive(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    login = TWITCH_USERNAME or "twitch"
    stream = None
    if bot.twitch and bot.twitch.configured:
        try:
            stream = await bot.twitch.get_stream()
        except Exception as e:
            await interaction.followup.send(f"⚠️ Twitch check failed: {e}", ephemeral=True)
            return
    stream = stream or {"id": "test", "user_login": login, "user_name": login,
                        "title": "Test stream: this is what announcements look like", "game_name": "Overwatch 2"}
    await bot.announce_live(interaction.guild, stream, test=True)
    await interaction.followup.send(f"Posted a test in {CH_LIVE}.", ephemeral=True)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not DISCORD_TOKEN:
        raise SystemExit("DISCORD_TOKEN is missing. Copy .env.example to .env and fill it in.")
    bot.run(DISCORD_TOKEN, log_handler=None)


if __name__ == "__main__":
    main()

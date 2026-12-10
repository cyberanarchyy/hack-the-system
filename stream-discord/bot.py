#!/usr/bin/env python3
"""
Stream community Discord bot.

  /setup    builds the whole server: roles, categories, channels, permissions
  /notify   lets members toggle the "Live Pings" role for go-live pings
  /testlive posts a sample go-live announcement (admins only)

Background jobs:
  * checks Twitch every minute and announces in #going-live when the stream starts,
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

ROLE_STREAMER = "Streamer"
ROLE_MOD = "Mod"
ROLE_BACKSTAGE = "Backstage"
ROLE_LIVE_PINGS = "Live Pings"

CH_WELCOME = "👋┃welcome"
CH_RULES = "📜┃rules"
CH_ANNOUNCE = "📢┃announcements"
CH_LIVE = "🔴┃going-live"
CH_NEWS = "🎯┃overwatch-news"
CH_MOD_LOG = "📋┃mod-log"
CH_BACKSTAGE = "🎬┃backstage-chat"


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
    Cat("📌 START HERE", "read_only", [
        Chan(CH_WELCOME, topic="Welcome to the community!"),
        Chan(CH_RULES, topic="Read these before chatting."),
        Chan(CH_ANNOUNCE, topic="Stream schedule and server news."),
        Chan(CH_LIVE, topic="The bot posts here when the stream goes live. Use /notify to get pinged."),
        Chan(CH_NEWS, topic="Overwatch patch notes, events and news, posted automatically."),
    ]),
    Cat("💬 COMMUNITY", "public", [
        Chan("💬┃general", topic="Hang out and chat."),
        Chan("📺┃stream-chat", topic="Talk about the stream while it's on.", slowmode=3),
        Chan("🎬┃clips-and-highlights", topic="Share your favourite clips from stream."),
        Chan("😂┃memes"),
        Chan("🌀┃off-topic"),
        Chan("🛋️ Hangout", kind="voice"),
    ]),
    Cat("🎮 GAMING", "public", [
        Chan("🔍┃looking-for-group", topic="Post your platform, rank, role and what you want to play."),
        Chan("🎉┃viewer-games", topic="Sign-ups and info for community game nights."),
        Chan("🎯 Overwatch 5-Stack", kind="voice", user_limit=5),
        Chan("🎮 Squad 1", kind="voice"),
        Chan("🎮 Squad 2", kind="voice"),
        Chan("🎉 Viewer Games", kind="voice"),
    ]),
    Cat("🛡️ MOD TEAM", "mods", [
        Chan("🛡️┃mod-chat", topic="Private mod discussion."),
        Chan(CH_MOD_LOG, topic="Notes on warnings, timeouts and bans."),
        Chan("🛡️ Mod Room", kind="voice"),
    ]),
    Cat("🔒 BACKSTAGE", "backstage", [
        Chan(CH_BACKSTAGE, topic="Private: streamer, mods and invited guests. The bot pings here when she goes live."),
        Chan("📝┃stream-plans", topic="Plans, ideas and to-dos for upcoming streams."),
        Chan("🎙️ On Air", kind="voice"),
        Chan("🤫 Green Room", kind="voice"),
    ]),
]

WELCOME_TEXT = (
    "# Welcome! 💜\n"
    "Glad you're here. Quick tour:\n"
    f"• Read the rules in the rules channel\n"
    f"• Want a ping when the stream starts? Type `/notify`\n"
    f"• Find people to play with in **🎮 GAMING**\n"
    f"• Overwatch news lands in the overwatch-news channel automatically"
)
RULES_TEXT = (
    "# Server rules\n"
    "1. Be kind. No harassment, hate speech or slurs.\n"
    "2. No spam, self-promo or unsolicited DMs.\n"
    "3. No backseating or spoilers in stream chat unless asked.\n"
    "4. Keep it SFW.\n"
    "5. Don't share anyone's personal information.\n"
    "6. Mods have the final say. Questions? Ask a mod.\n"
)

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
        color=0x9146FF,
        description=f"**{stream.get('user_name', login)}** is live! Come hang out 💜",
    )
    embed.set_author(name=f"{stream.get('user_name', login)} is LIVE", url=url, icon_url=avatar)
    if stream.get("game_name"):
        embed.add_field(name="Playing", value=stream["game_name"], inline=True)
    embed.add_field(name="Watch", value=f"[twitch.tv/{login}]({url})", inline=True)
    thumb = stream.get("thumbnail_url", "")
    if thumb:
        # cache-buster so Discord shows a fresh preview each stream
        embed.set_image(url=thumb.replace("{width}", "1280").replace("{height}", "720") + f"?t={int(time.time())}")
    if avatar:
        embed.set_thumbnail(url=avatar)
    embed.set_footer(text="Use /notify to get pinged next time")
    return embed


def watch_button(login: str) -> discord.ui.View:
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label="Watch on Twitch", url=f"https://twitch.tv/{login}", emoji="🔴"))
    return view


# ── Bot ───────────────────────────────────────────────────────────────────────


class StreamBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default())
        self.state = load_state()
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
            content=f"{ping}🔴 **{name} just went live!**" + (" *(test)*" if test else ""),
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
            await backstage.send(f"🔴 **On air!** Stream started: *{stream.get('title', '')}*. Good luck! 💜")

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
            embed.description = "Stream has ended. Thanks for hanging out! 💜"
            embed.set_footer(text="Use /notify to get pinged next time")
            await msg.edit(content="⚫ Stream ended. Catch the next one!", embed=embed)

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
                title=entry.get("title", "Overwatch news")[:256],
                url=entry.get("link"),
                color=0xF99E1A,
            )
            source = entry.get("source", {}).get("title") or feed.feed.get("title", "")
            if source:
                embed.set_footer(text=source[:2048])
            await ch.send(embed=embed)

    @news_loop.before_loop
    async def _before_news(self) -> None:
        await self.wait_until_ready()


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
    streamer_perms.update(manage_channels=True, manage_roles=True, manage_events=True, mention_everyone=True,
                          priority_speaker=True)
    roles = {
        ROLE_STREAMER: await ensure_role(guild, ROLE_STREAMER, permissions=streamer_perms,
                                         colour=discord.Colour(0x9146FF), hoist=True),
        ROLE_MOD: await ensure_role(guild, ROLE_MOD, permissions=mod_perms,
                                    colour=discord.Colour(0x2ECC71), hoist=True),
        ROLE_BACKSTAGE: await ensure_role(guild, ROLE_BACKSTAGE, colour=discord.Colour(0xE91E63)),
        ROLE_LIVE_PINGS: await ensure_role(guild, ROLE_LIVE_PINGS, mentionable=False),
    }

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

    # Give whoever ran /setup the Streamer role if nobody has it yet.
    member = interaction.user
    if isinstance(member, discord.Member) and not roles[ROLE_STREAMER].members:
        try:
            await member.add_roles(roles[ROLE_STREAMER], reason="Server setup")
        except discord.HTTPException:
            pass

    summary = f"✅ Server is set up. Created {len(created)} channel(s)." if created else \
        "✅ Everything already existed. Permissions refreshed."
    summary += (f"\n\nNext: give mods the **{ROLE_MOD}** role and trusted friends **{ROLE_BACKSTAGE}** "
                f"(Server Settings → Members). Members get **{ROLE_LIVE_PINGS}** with `/notify`.")
    await interaction.followup.send(summary, ephemeral=True)


@bot.tree.command(description="Turn go-live pings on or off for yourself.")
@app_commands.guild_only()
async def notify(interaction: discord.Interaction):
    role = discord.utils.get(interaction.guild.roles, name=ROLE_LIVE_PINGS)
    if role is None:
        await interaction.response.send_message("Ask an admin to run /setup first.", ephemeral=True)
        return
    member = interaction.user
    if role in member.roles:
        await member.remove_roles(role, reason="/notify")
        await interaction.response.send_message("🔕 You won't be pinged when the stream goes live.", ephemeral=True)
    else:
        await member.add_roles(role, reason="/notify")
        await interaction.response.send_message("🔔 You'll be pinged when the stream goes live!", ephemeral=True)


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

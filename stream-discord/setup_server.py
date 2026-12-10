#!/usr/bin/env python3
"""
One-off server builder over Discord's REST API: no gateway connection, so it can be run
from anywhere the bot token is available. Creates the same roles, categories, channels
and permissions as the bot's /setup command, using the LAYOUT in bot.py. Safe to re-run.

    DISCORD_TOKEN=... python setup_server.py <server id> [owner user id]
"""
from __future__ import annotations

import os
import sys
import time

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bot import (LAYOUT, RANKS, RULES_TEXT, WELCOME_TEXT, CH_RULES, CH_WELCOME,  # noqa: E402
                 ROLE_BACKSTAGE, ROLE_LIVE_PINGS, ROLE_MOD, ROLE_STREAMER)

# Names from the first (plain) version, in LAYOUT order, so an existing server is renamed
# to the current theme instead of getting a second set of channels.
OLD_ROLES = {"Streamer": ROLE_STREAMER, "🐉 Dragon Queen": ROLE_STREAMER, "Mod": ROLE_MOD, "Backstage": ROLE_BACKSTAGE, "Live Pings": ROLE_LIVE_PINGS}
OLD_LAYOUT = [
    ("📌 START HERE", ["👋┃welcome", "📜┃rules", "📢┃announcements", "🔴┃going-live", "🎯┃overwatch-news"]),
    ("💬 COMMUNITY", ["💬┃general", "📺┃stream-chat", "🎬┃clips-and-highlights", "😂┃memes", "🌀┃off-topic",
                     "🛋️ Hangout"]),
    ("🎮 GAMING", ["🔍┃looking-for-group", "🎉┃viewer-games", "🎯 Overwatch 5-Stack", "🎮 Squad 1", "🎮 Squad 2",
                  "🎉 Viewer Games"]),
    ("🛡️ MOD TEAM", ["🛡️┃mod-chat", "📋┃mod-log", "🛡️ Mod Room"]),
    ("🔒 BACKSTAGE", ["🎬┃backstage-chat", "📝┃stream-plans", "🎙️ On Air", "🤫 Green Room"]),
]
OLD_CATS = {old: new for (old, _), new in zip(OLD_LAYOUT, LAYOUT)}

API = "https://discord.com/api/v10"
S = requests.Session()
S.headers.update({"Authorization": f"Bot {os.getenv('DISCORD_TOKEN', '')}",
                  "User-Agent": "DiscordBot (stream-community-setup, 1.0)"})

# permission bits
VIEW, SEND, CONNECT, REACT = 1 << 10, 1 << 11, 1 << 20, 1 << 6
EMBED, MANAGE_MSG, MENTION_ALL = 1 << 14, 1 << 13, 1 << 17
PUB_THREADS, PRIV_THREADS = 1 << 35, 1 << 36
KICK, BAN, MODERATE, NICKS, MUTE, DEAFEN, MOVE, AUDIT = 1 << 1, 1 << 2, 1 << 40, 1 << 27, 1 << 22, 1 << 23, 1 << 24, 1 << 7
MANAGE_CH, MANAGE_ROLES, MANAGE_EVENTS, PRIORITY = 1 << 4, 1 << 28, 1 << 33, 1 << 8
MOD_PERMS = KICK | BAN | MODERATE | MANAGE_MSG | NICKS | MUTE | DEAFEN | MOVE | AUDIT
MANAGE_GUILD, MANAGE_EXPRESSIONS, CREATE_EXPRESSIONS = 1 << 5, 1 << 30, 1 << 43
MANAGE_WEBHOOKS, MANAGE_THREADS, CREATE_EVENTS, INSIGHTS = 1 << 29, 1 << 34, 1 << 44, 1 << 19
# The streamer runs her own server: icon, banner, name, emojis/stickers, events, webhooks, insights.
STREAMER_PERMS = (MOD_PERMS | MANAGE_CH | MANAGE_ROLES | MANAGE_EVENTS | MENTION_ALL | PRIORITY | MANAGE_GUILD
                  | MANAGE_EXPRESSIONS | CREATE_EXPRESSIONS | MANAGE_WEBHOOKS | MANAGE_THREADS | CREATE_EVENTS | INSIGHTS)


def call(method: str, path: str, **kw):
    while True:
        r = S.request(method, API + path, **kw)
        if r.status_code == 429:
            time.sleep(float(r.json().get("retry_after", 1)) + 0.2)
            continue
        if r.status_code >= 400:
            raise SystemExit(f"{method} {path} failed: {r.status_code} {r.text[:300]}")
        return r.json() if r.content else None


def ow(id_: str, type_: int, allow: int = 0, deny: int = 0) -> dict:
    return {"id": id_, "type": type_, "allow": str(allow), "deny": str(deny)}


def overwrites(access: str, guild_id: str, bot_id: str, roles: dict) -> list[dict]:
    staff = [roles[ROLE_STREAMER], roles[ROLE_MOD]]
    o = [ow(bot_id, 1, allow=VIEW | SEND | EMBED | MANAGE_MSG | MENTION_ALL | CONNECT)]
    if access == "read_only":
        o.append(ow(guild_id, 0, allow=REACT, deny=SEND | PUB_THREADS | PRIV_THREADS))
        o += [ow(r, 0, allow=SEND | MENTION_ALL) for r in staff]
    elif access in ("mods", "backstage"):
        o.append(ow(guild_id, 0, deny=VIEW))
        allowed = staff + ([roles[ROLE_BACKSTAGE]] if access == "backstage" else [])
        o += [ow(r, 0, allow=VIEW | CONNECT) for r in allowed]
    return o


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    gid = sys.argv[1]
    owner_id = sys.argv[2] if len(sys.argv) > 2 else None
    me = call("GET", "/users/@me")
    guild = call("GET", f"/guilds/{gid}")
    print(f"Bot {me['username']} → server {guild['name']}")

    # roles
    existing = {r["name"]: r for r in call("GET", f"/guilds/{gid}/roles")}
    for old, new in OLD_ROLES.items():
        if old in existing and new not in existing:
            existing[new] = call("PATCH", f"/guilds/{gid}/roles/{existing.pop(old)['id']}", json={"name": new})
            print(f"  role renamed: {old} → {new}")
    specs = {
        ROLE_STREAMER: {"permissions": str(STREAMER_PERMS), "color": 0xFFD700, "hoist": True},
        ROLE_MOD: {"permissions": str(MOD_PERMS), "color": 0xB3001B, "hoist": True},
        ROLE_BACKSTAGE: {"permissions": "0", "color": 0x8A2BE2, "hoist": True},
        ROLE_LIVE_PINGS: {"permissions": "0", "color": 0, "mentionable": False, "hoist": False},
        **{name: {"permissions": "0", "color": colour, "hoist": need > 0} for name, need, colour in RANKS},
    }
    roles = {}
    for name, spec in specs.items():
        if name in existing:
            roles[name] = existing[name]["id"]
            update = {"color": spec["color"], "hoist": spec["hoist"]}
            if name in (ROLE_STREAMER, ROLE_MOD):
                update["permissions"] = spec["permissions"]
            call("PATCH", f"/guilds/{gid}/roles/{roles[name]}", json=update)
            print(f"  role updated: {name}")
        else:
            roles[name] = call("POST", f"/guilds/{gid}/roles", json={"name": name, **spec})["id"]
            print(f"  role created: {name}")

    # role order: streamer, Vampire, Coven, ranks (highest first), Summoned; all below the bot
    all_roles = call("GET", f"/guilds/{gid}/roles")
    bot_member = call("GET", f"/guilds/{gid}/members/{me['id']}")
    bot_top = max((r["position"] for r in all_roles if r["id"] in bot_member["roles"]), default=1)
    order = [ROLE_STREAMER, ROLE_MOD, ROLE_BACKSTAGE, *[n for n, _, _ in reversed(RANKS)], ROLE_LIVE_PINGS]
    for _ in range(2):  # Discord sometimes misapplies a bulk reorder on the first pass
        call("PATCH", f"/guilds/{gid}/roles",
             json=[{"id": roles[n], "position": max(1, bot_top - 1 - i)} for i, n in enumerate(order)])
    print("  roles ordered")

    # categories and channels
    channels = call("GET", f"/guilds/{gid}/channels")
    for old_cat, old_names in OLD_LAYOUT:
        cat = next((c for c in channels if c["type"] == 4 and c["name"] == old_cat), None)
        if not cat:
            continue
        new_cat = OLD_CATS[old_cat]
        call("PATCH", f"/channels/{cat['id']}", json={"name": new_cat.name})
        cat["name"] = new_cat.name
        print(f"  renamed category {old_cat} → {new_cat.name}")
        for old_name, new_chan in zip(old_names, new_cat.channels):
            ch = next((x for x in channels if x.get("parent_id") == cat["id"] and x["name"] == old_name), None)
            if ch:
                body = {"name": new_chan.name}
                if new_chan.kind == "text":
                    body["topic"] = new_chan.topic or None
                ch.update(call("PATCH", f"/channels/{ch['id']}", json=body))
                print(f"    renamed {old_name} → {ch['name']}")
    text_ids = {}
    for pos, cat_def in enumerate(LAYOUT):
        perms = overwrites(cat_def.access, gid, me["id"], roles)
        cat = next((c for c in channels if c["type"] == 4 and c["name"] == cat_def.name), None)
        if cat:
            call("PATCH", f"/channels/{cat['id']}", json={"permission_overwrites": perms})
            print(f"  category updated: {cat_def.name}")
        else:
            cat = call("POST", f"/guilds/{gid}/channels",
                       json={"name": cat_def.name, "type": 4, "position": pos, "permission_overwrites": perms})
            print(f"  category created: {cat_def.name}")
        for c in cat_def.channels:
            ctype = 0 if c.kind == "text" else 2
            ch = next((x for x in channels if x.get("parent_id") == cat["id"] and x["type"] == ctype
                       and x["name"] == c.name), None)
            if ch:
                body = {"permission_overwrites": perms}
                if ctype == 0:
                    body["topic"] = c.topic or None
                call("PATCH", f"/channels/{ch['id']}", json=body)
                print(f"    exists: {c.name}")
            else:
                body = {"name": c.name, "type": ctype, "parent_id": cat["id"], "permission_overwrites": perms}
                if ctype == 0:
                    body.update(topic=c.topic or None, rate_limit_per_user=c.slowmode)
                elif c.user_limit:
                    body["user_limit"] = c.user_limit
                ch = call("POST", f"/guilds/{gid}/channels", json=body)
                print(f"    created: {c.name}")
            if ctype == 0:
                text_ids[c.name] = ch["id"]

    # starter messages (only into empty channels)
    for name, text in ((CH_WELCOME, WELCOME_TEXT), (CH_RULES, RULES_TEXT)):
        cid = text_ids.get(name)
        if not cid:
            continue
        msgs = call("GET", f"/channels/{cid}/messages", params={"limit": 50})
        mine = [m for m in msgs if m["author"]["id"] == me["id"]]
        if mine:  # refresh the bot's own starter message to the current text
            if mine[-1]["content"] != text:
                call("PATCH", f"/channels/{cid}/messages/{mine[-1]['id']}", json={"content": text})
                print(f"  updated starter message in {name}")
        elif not msgs:
            msg = call("POST", f"/channels/{cid}/messages", json={"content": text})
            call("PUT", f"/channels/{cid}/pins/{msg['id']}")
            print(f"  posted and pinned starter message in {name}")

    if owner_id:
        call("PUT", f"/guilds/{gid}/members/{owner_id}/roles/{roles[ROLE_STREAMER]}")
        print(f"  gave {ROLE_STREAMER} role to {owner_id}")
    print("Done.")


if __name__ == "__main__":
    main()

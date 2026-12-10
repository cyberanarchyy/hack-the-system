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
from bot import (LAYOUT, RULES_TEXT, WELCOME_TEXT, CH_RULES, CH_WELCOME,  # noqa: E402
                 ROLE_BACKSTAGE, ROLE_LIVE_PINGS, ROLE_MOD, ROLE_STREAMER)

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
STREAMER_PERMS = MOD_PERMS | MANAGE_CH | MANAGE_ROLES | MANAGE_EVENTS | MENTION_ALL | PRIORITY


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
    specs = {
        ROLE_STREAMER: {"permissions": str(STREAMER_PERMS), "color": 0x9146FF, "hoist": True},
        ROLE_MOD: {"permissions": str(MOD_PERMS), "color": 0x2ECC71, "hoist": True},
        ROLE_BACKSTAGE: {"permissions": "0", "color": 0xE91E63},
        ROLE_LIVE_PINGS: {"permissions": "0", "mentionable": False},
    }
    roles = {}
    for name, spec in specs.items():
        if name in existing:
            roles[name] = existing[name]["id"]
            print(f"  role exists: {name}")
        else:
            roles[name] = call("POST", f"/guilds/{gid}/roles", json={"name": name, **spec})["id"]
            print(f"  role created: {name}")

    # categories and channels
    channels = call("GET", f"/guilds/{gid}/channels")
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
                call("PATCH", f"/channels/{ch['id']}", json={"permission_overwrites": perms})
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
        if cid and not call("GET", f"/channels/{cid}/messages", params={"limit": 1}):
            msg = call("POST", f"/channels/{cid}/messages", json={"content": text})
            call("PUT", f"/channels/{cid}/pins/{msg['id']}")
            print(f"  posted and pinned starter message in {name}")

    if owner_id:
        call("PUT", f"/guilds/{gid}/members/{owner_id}/roles/{roles[ROLE_STREAMER]}")
        print(f"  gave {ROLE_STREAMER} role to {owner_id}")
    print("Done.")


if __name__ == "__main__":
    main()

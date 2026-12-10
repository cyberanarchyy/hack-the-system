#!/usr/bin/env python3
"""
Creates the self-roles in bot.SELF_ROLE_PROMPTS and shows them to new members through Discord's
Onboarding screen (members can change them later under "Channels & Roles"). Works without the
bot running. Onboarding needs a Community server, so this turns Community on if it is off:
rules channel = the rules channel, community updates go to the mod channel, members need a
verified email, and Discord scans media from everyone.

    DISCORD_TOKEN=... python setup_onboarding.py <server id>
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bot import CH_RULES, LAYOUT, ONBOARDING_QUESTIONS, SELF_ROLE_PROMPTS  # noqa: E402
from setup_server import call  # noqa: E402

MOD_CHANNEL_HINT = "ᴠᴀᴍᴘɪʀᴇ-ᴄᴏᴜɴᴄɪʟ"


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    gid = sys.argv[1]
    guild = call("GET", f"/guilds/{gid}")
    channels = call("GET", f"/guilds/{gid}/channels")
    by_name = {c["name"]: c for c in channels}

    # 1. Community
    if "COMMUNITY" not in guild["features"]:
        mod_ch = next(c for c in channels if MOD_CHANNEL_HINT in c["name"])
        call("PATCH", f"/guilds/{gid}", json={
            "features": guild["features"] + ["COMMUNITY"],
            "verification_level": max(1, guild["verification_level"]),
            "explicit_content_filter": 2,
            "rules_channel_id": by_name[CH_RULES]["id"],
            "public_updates_channel_id": mod_ch["id"],
        })
        print("Community turned on")

    # 2. Roles (plain colour, not hoisted, so rank colours stay on show), placed under the rank roles
    roles = {r["name"]: r for r in call("GET", f"/guilds/{gid}/roles")}
    for _, _, options in SELF_ROLE_PROMPTS:
        for _, name, _ in options:
            if name not in roles:
                roles[name] = call("POST", f"/guilds/{gid}/roles",
                                   json={"name": name, "permissions": "0", "mentionable": False})
                print(f"  role created: {name}")

    # 3. Onboarding: default channels = every channel in the public categories
    public_cats = {by_name[c.name]["id"] for c in LAYOUT if c.access in ("public", "read_only") and c.name in by_name}
    default_ids = [c["id"] for c in channels if c.get("parent_id") in public_cats]
    prompts = []
    for i, (title, single, options) in enumerate(SELF_ROLE_PROMPTS):
        prompts.append({
            "id": str(i + 1),
            "type": 0,
            "title": title,
            "single_select": single,
            "required": False,
            "in_onboarding": i < ONBOARDING_QUESTIONS,
            "options": [{
                "id": f"{i + 1}{j:02d}",
                "title": name,
                "description": desc or None,
                "emoji_name": emoji,
                "role_ids": [roles[name]["id"]],
                "channel_ids": [],
            } for j, (emoji, name, desc) in enumerate(options)],
        })
    result = call("PUT", f"/guilds/{gid}/onboarding",
                  json={"prompts": prompts, "default_channel_ids": default_ids, "enabled": True, "mode": 0})
    print(f"Onboarding on: {len(result['prompts'])} questions, {len(result['default_channel_ids'])} default channels")


if __name__ == "__main__":
    main()

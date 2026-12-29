"""The Discord bot's two chores (deploy/README.md; the bot itself is app/server/discord_bot.py):

    py -3.14 app/dev/discord_admin.py register      registers /cortex in every server, and prints the install link.
                                                    Needs DISCORD_APPLICATION_ID and DISCORD_BOT_TOKEN (.env)
    python app/dev/discord_admin.py usage           each server's commands and how they ended, from the bot's log
"""

import argparse
import collections
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
for folder in ("agent", "ingest", "app/server"):
    sys.path.insert(0, str(ROOT / folder))

import httpx  # noqa: E402

import discord_bot  # noqa: E402
from platform_clients import load_env  # noqa: E402

COMMAND = {
    "name": "cortex", "type": 1,  # a slash command
    "description": "Ask about official Brawlhalla esports results",
    "options": [{"type": 3, "name": "question", "required": True, "max_length": discord_bot.LONGEST_QUESTION,
                 "description": "Goes to Google's free Gemini, which may use it to improve its products"}],
    "integration_types": [0], "contexts": [0],  # added to servers and asked in them: the limits are per server
}


def install_link(application):
    return ("https://discord.com/oauth2/authorize"
            f"?client_id={application}&permissions=0&scope=bot+applications.commands")


def register(application, token, transport=None):
    """Creates /cortex, or updates it when it exists; Discord goes by the name. Other commands are left alone."""
    with httpx.Client(transport=transport, headers=discord_bot.HEADERS, timeout=30) as client:
        response = client.post(f"{discord_bot.API}/applications/{application}/commands", json=COMMAND,
                               headers={"Authorization": f"Bot {token}"})
    if not response.is_success:
        sys.exit(f"Discord refused the command ({response.status_code}): {response.text}")
    print(f"/cortex is registered. Install link:\n{install_link(application)}")


def usage(path):
    """A line for each server, the busiest first."""
    servers = collections.defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        one = json.loads(line)
        servers[one["server"]].append(one)
    if not servers:
        return "No commands yet."
    out = []
    for server, asked in sorted(servers.items(), key=lambda s: -len(s[1])):
        ended = collections.Counter(a["outcome"] for a in asked).most_common()
        out.append(f"{server}: {len(asked)} commands, {asked[0]['at'][:10]} to {asked[-1]['at'][:10]} ("
                   + ", ".join(f"{how} {n}" for how, n in ended) + ")")
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Register the Discord bot's command, or sum up its use.")
    parser.add_argument("what", choices=["register", "usage"])
    if parser.parse_args(argv).what == "usage":
        print(usage(discord_bot.LOG))
        return
    load_env()
    application, token = (os.environ.get(k, "").strip() for k in ("DISCORD_APPLICATION_ID", "DISCORD_BOT_TOKEN"))
    if not (application and token):
        sys.exit("Set DISCORD_APPLICATION_ID and DISCORD_BOT_TOKEN in .env first.")
    register(application, token)


if __name__ == "__main__":
    main()

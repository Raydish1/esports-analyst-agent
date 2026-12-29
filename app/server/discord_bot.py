"""The Discord bot: /cortex, answered by the web app's own queue and agent. Discord posts each command to this server
(an interactions endpoint), so there's no gateway connection, no second process and no message the bot could read.

    POST /discord/interactions      signed by Discord (Ed25519, DISCORD_PUBLIC_KEY); anything else gets a 401

Discord wants a reply within 3 seconds and allows edits to it for 15 minutes. So a question within its limits is answered
"thinking" at once, and joins the worker's queue after that: opening a conversation took 6 s just after a start
(2026-12-29). Its answer then replaces the "thinking", and its stat cards are added one by one as they're drawn, so a
card that fails never costs the answer. A question refused at once, such as one over a limit, gets a reply only its
asker sees.

Each /cortex is a conversation of its own: there are no follow-ups. Questions a day are limited per user and per server
(DailyLimits), on the model pool's Pacific day. Every command is a line of LOG with its server, never its user.
app/dev/discord_admin.py registers the command and sums up the log.
"""

import asyncio
import base64
import json
import os
import re
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool

import events
import figures
import pool
import worker as workers

FOLDER = figures.ROOT / "data" / "discord"  # on Fly, the volume
LIMITS, LOG = FOLDER / "limits.json", FOLDER / "requests.jsonl"
USER_DAILY, SERVER_DAILY = 20, 100  # the free models answer about 330 questions a day for everyone, the page included
API = "https://discord.com/api/v10"
# Discord refuses requests without a user agent of this form
HEADERS = {"User-Agent": "DiscordBot (https://www.python-httpx.org, 1.0)"}
PING, COMMAND = 1, 2  # interaction types
PONG, MESSAGE, DEFERRED = 1, 4, 5  # reply types
EPHEMERAL = 64  # only the asker sees it
LONGEST_QUESTION = 500  # as the page's (main.Question)
LONGEST = 1900  # characters in a message: Discord's most is 2,000
QUOTED = 300  # characters of the question shown above its answer
MOST_CARDS = 10  # attachments a message can have
EXPIRES = 14 * 60  # seconds: Discord takes edits for 15 minutes
CUT = "\n… (cut to fit Discord: <https://brawlhalla-cortex.fly.dev> has room for the whole answer)"
PICK = "To pick one, run /cortex again with that player's exact name."
LATE = "This took too long to answer. Try again in a few minutes."
RESET = "Questions start again at midnight Pacific time (3 a.m. Eastern)."


def public_key(text):
    """DISCORD_PUBLIC_KEY as a key, or None when it isn't set. A malformed one leaves the bot off, and the site up."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        return Ed25519PublicKey.from_public_bytes(bytes.fromhex(text))
    except ValueError:
        print("DISCORD_PUBLIC_KEY isn't an Ed25519 public key (64 hex digits): the Discord bot is off.")
        return None


def signed(key, signature, timestamp, body):
    try:
        key.verify(bytes.fromhex(signature), timestamp.encode() + body)
        return True
    except (ValueError, InvalidSignature):
        return False


class DailyLimits:
    """How many questions each user and each server asked today, saved at path so a restart doesn't forget them. The day
    is the pool's, which starts at midnight Pacific, when Google's free quota does."""

    def __init__(self, path=None, user=USER_DAILY, server=SERVER_DAILY, day=pool.pacific_day):
        self.path, self.most, self.day = path, {"user": user, "server": server}, day
        self.lock, self.today, self.used = threading.Lock(), day(), {"user": {}, "server": {}}
        if path and path.exists():
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                saved = {}
            if saved.get("day") == self.today:
                self.used = saved["used"]

    def take(self, user, server):
        """Counts a question, or returns whose limit it would pass ("user" or "server") and counts nothing."""
        with self.lock:
            if self.day() != self.today:
                self.today, self.used = self.day(), {"user": {}, "server": {}}
            for kind, who in (("user", user), ("server", server)):
                if self.used[kind].get(who, 0) >= self.most[kind]:
                    return kind
            self.add(user, server, 1)
            return None

    def refund(self, user, server):
        """A question counted never reached a model."""
        with self.lock:
            self.add(user, server, -1)

    def add(self, user, server, n):
        for kind, who in (("user", user), ("server", server)):
            self.used[kind][who] = max(0, self.used[kind].get(who, 0) + n)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"day": self.today, "used": self.used}), encoding="utf-8")
            os.replace(temporary, self.path)


# The reply's text

def cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def discord_markdown(text):
    """An answer's markdown as Discord shows it. Discord has no tables, so each row becomes a list item; and it reads
    _, ~ and | as formatting, which the page doesn't, so a name such as V3M_T4NQUIL0 keeps them."""
    lines, out, i = text.split("\n"), [], 0
    while i < len(lines):
        rule = i + 1 < len(lines) and re.fullmatch(r"\s*\|?(\s*:?-{2,}:?\s*\|?)+\s*", lines[i + 1])
        if lines[i].strip().startswith("|") and rule:
            out.append(" · ".join(cells(lines[i])))
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                out.append("- " + " · ".join(cells(lines[i])))
                i += 1
        else:
            out.append(lines[i])
            i += 1
    parts = re.split(r"(`[^`]+`)", "\n".join(out))
    return "".join(p if p.startswith("`") else re.sub(r"([_~|])", r"\\\1", p) for p in parts)


def clip(text, room):
    """The text within room characters, cut at the end of a line or a word, and saying so."""
    if len(text) <= room:
        return text
    kept = text[:room - len(CUT)]
    at = kept.rfind("\n")
    at = at if at > len(kept) // 2 else kept.rfind(" ")
    return (kept[:at] if at > 0 else kept).rstrip() + CUT


def message(question, event):
    """The message for a question's last event, an answer or an error, under the question: its notes on what the checks
    couldn't confirm come before the answer, so a long answer never cuts them off."""
    short = question if len(question) <= QUOTED else question[:QUOTED - 1] + "…"
    # escaped, so nobody can have the bot post a link or a heading of theirs
    top = ["> " + re.sub(r"([\\*_~`|<>\[\]()#:/])", r"\\\1", short)]
    if event["type"] == "error":
        body = event["message"]
    elif event["problem"]:
        body = event["problem"]
    else:
        top += ["*" + discord_markdown(note) + "*" for note in event["notes"]]
        body = discord_markdown(event["text"] or "")
        if event["suggestions"]:
            body += "\n" + PICK
    above = clip("\n".join(top), LONGEST // 2) + "\n"
    return above + clip(body, LONGEST - len(above))


def outcome(event):
    """How a question ended, in a word or two, for the log."""
    said = event["message"] if event["type"] == "error" else event["problem"]
    if not said:
        return event["outcome"]
    return {events.BUSY: "busy", events.TOMORROW: "day used up", LATE: "too late"}.get(said, "failed")


@dataclass
class Asked:
    """A question to answer, and where its answer goes."""
    question: str
    user: str
    server: str
    application: str
    token: str  # lets anyone edit the reply for 15 minutes: never printed or logged
    at: float


class Bot:
    """renderer: draws a card as a base64 JPEG (mcp_server.Renderer), or None for answers without cards.
    transport: httpx's, for the tests."""

    def __init__(self, key, worker, renderer=None, limits=None, log=None, transport=None, poll=0.5, pause=1.0,
                 expires=EXPIRES):
        self.key, self.worker, self.renderer, self.log, self.transport = key, worker, renderer, log, transport
        self.limits = limits or DailyLimits()
        self.poll, self.pause, self.expires = poll, pause, expires
        self.logging = threading.Lock()

    # Taking a question, within Discord's 3 seconds

    def take(self, interaction):
        """The reply to a command, and the question to finish (Asked) when it was taken."""
        def refuse(text):
            return {"type": MESSAGE, "data": {"content": text, "flags": EPHEMERAL}}, None

        data, server = interaction.get("data") or {}, interaction.get("guild_id")
        if interaction.get("type") != COMMAND or data.get("name") != "cortex":
            return refuse("Cortex only knows /cortex.")
        if not server:
            return refuse("Ask Cortex in a server, not in a direct message.")
        given = next((o.get("value") for o in data.get("options") or [] if o.get("name") == "question"), "")
        question = " ".join(str(given).split())
        if not question:
            return refuse("The question is empty.")
        if len(question) > LONGEST_QUESTION:
            return refuse(f"That question is too long: {LONGEST_QUESTION} characters at most.")
        user = interaction["member"]["user"]["id"]
        over = self.limits.take(user, server)
        if over:
            self.record(server, f"{over} limit")
            whose = "You've asked your" if over == "user" else "This server has asked its"
            return refuse(f"{whose} {self.limits.most[over]} questions for today. {RESET}")
        return {"type": DEFERRED}, Asked(question, user, server, interaction["application_id"], interaction["token"],
                                         time.monotonic())

    # Answering it, in the background

    def submit(self, question):
        return self.worker.submit(self.worker.open().id, question)

    async def finish(self, asked):
        def last():
            return next((e for e in list(job.events) if e["type"] in ("answer", "error")), None)

        try:
            job = await run_in_threadpool(self.submit, asked.question)
        except workers.Full as e:
            event, how, ran = events.error(e), "queue full", False
        else:
            await self.until(asked, last)
            event = last() or events.error(LATE)
            how, ran = outcome(event), not last() or any(e["type"] == "started" for e in list(job.events))
        if not ran:  # the queue or every model was full
            await run_in_threadpool(self.limits.refund, asked.user, asked.server)
        sent = await self.edit(asked, {"content": message(asked.question, event), "allowed_mentions": {"parse": []}}) is not None
        await run_in_threadpool(self.record, asked.server, how if sent else "not delivered",
                                round(time.monotonic() - asked.at, 1))
        if sent and event["type"] == "answer" and self.renderer:
            await self.until(asked, lambda: job.finished)
            await self.attach(asked, [c for e in list(job.events) if e["type"] == "figures" for c in e["figures"]])

    async def until(self, asked, done):
        """Waits for done() or the reply's expiry. It looks now and then, and never blocks a thread: the page's event
        streams hold the event loop's few threads (asyncio.to_thread), and Discord allows only 3 seconds."""
        while not done() and time.monotonic() - asked.at < self.expires:
            await asyncio.sleep(self.poll)

    async def attach(self, asked, cards):
        """Adds each card to the answer as an image as soon as it's drawn, leaving out any that can't be."""
        kept = []  # the images the message has: an edit drops those it doesn't list
        for n, card in enumerate(cards[:MOST_CARDS], start=1):
            try:
                drawn = base64.b64decode(await self.renderer.draw(card, card.get("initial")))
                alt = (figures.card_summary(card) or "A stat card")[:1000]
            except Exception:
                traceback.print_exc()
                continue
            name = f"card-{n}.jpg"
            edited = await self.edit(asked, {"attachments": [*kept, {"id": 0, "filename": name, "description": alt}]},
                                     {"files[0]": (name, drawn, "image/jpeg")})
            if edited is not None:
                kept = [{"id": a["id"]} for a in edited.get("attachments", [])]
                print(f"Discord: card {n} of {len(cards)}, {time.monotonic() - asked.at:.1f} s after the question")

    async def edit(self, asked, payload, files=None):
        """Edits the reply: the message as Discord then has it, or None if it refused. A 404 can mean the "thinking" reply
        hasn't reached Discord yet, so it's tried again, as an outage or a rate limit is. Failures are printed without the
        address: it has the token."""
        url = f"{API}/webhooks/{asked.application}/{asked.token}/messages/@original"
        body = {"data": {"payload_json": json.dumps(payload)}, "files": files} if files else {"json": payload}
        async with httpx.AsyncClient(transport=self.transport, headers=HEADERS, timeout=30) as client:
            for attempt in range(3):
                wait = self.pause * (1 + 2 * attempt)
                try:
                    response = await client.patch(url, **body)
                except httpx.HTTPError as e:
                    print(f"Discord: an edit failed ({type(e).__name__}).")
                else:
                    if response.is_success:
                        return response.json()
                    print(f"Discord: an edit got {response.status_code}: {response.text[:200]}")
                    if response.status_code == 429:
                        wait = min(float(response.headers.get("retry-after") or wait), 30)
                    elif response.status_code != 404 and response.status_code < 500:
                        return None
                if attempt < 2:
                    await asyncio.sleep(wait)
        return None

    def record(self, server, how, seconds=None):
        """One line for each command: when, the server's ID, how it ended, and the seconds it took."""
        print(f"Discord: server {server}, {how}" + (f", {seconds} s" if seconds is not None else ""))
        if self.log:
            line = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "server": server, "outcome": how,
                    "seconds": seconds}
            with self.logging:
                self.log.parent.mkdir(parents=True, exist_ok=True)
                with self.log.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(line) + "\n")


def add(app, bot):
    """Adds the endpoint to the app."""
    running = set()  # the event loop keeps only weak references to its tasks

    @app.post("/discord/interactions")
    async def interactions(request: Request):
        body = await request.body()
        if not signed(bot.key, request.headers.get("x-signature-ed25519", ""),
                      request.headers.get("x-signature-timestamp", ""), body):
            raise HTTPException(401, "Bad signature.")
        interaction = json.loads(body)
        if interaction.get("type") == PING:
            return {"type": PONG}
        reply, asked = await run_in_threadpool(bot.take, interaction)
        if asked:
            task = asyncio.create_task(bot.finish(asked))
            running.add(task)
            task.add_done_callback(running.discard)
        return reply


def settings(env):
    """What create_app needs to turn the bot on (its discord), from the environment, or None without a usable key."""
    key = public_key(env.get("DISCORD_PUBLIC_KEY"))
    if key is None:
        return None
    limits = DailyLimits(LIMITS, user=int(env.get("DISCORD_USER_DAILY") or USER_DAILY),
                         server=int(env.get("DISCORD_SERVER_DAILY") or SERVER_DAILY))
    print("The Discord bot is at /discord/interactions.")
    return {"key": key, "limits": limits, "log": LOG}

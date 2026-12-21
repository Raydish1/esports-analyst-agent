"""The web app's pool of free models (2026-12-21), so the public site answers on more than one model's free quota and
answers several visitors at once.

Google's free tier limits each model separately, per project: requests a minute, input tokens a minute, and requests a
day, the day ending at midnight Pacific. So each model in the pool has a Quota that counts its own use against its own
limits, kept below them by a margin (SHARE), and the day's count is saved to disk on the web app (data/pool/usage.json)
so a restart doesn't forget it. Google's refusals (429) say which limit they hit, and the quota believes them: a
minute's pauses the model for the wait Google asks, a day's marks it used up until midnight Pacific. That also covers
requests the site can't see, such as an evaluation run elsewhere with the same key.

A question is placed on the model with the most room for one (Pool.claim; room is counted in questions: the least of
the requests and tokens left this minute and the requests left today, each over a question's cost), ties going to the
model listed first, and holds what it's expected to use there (a Ticket) until it ends, so questions answered at once
can't overbook a model's minute. A PoolChat answers one conversation, called as react.chat is. A question stays on its
model for its whole tool loop unless that model's minute or day runs out or Google refuses it: then it moves to
another model with room, which gets the history without the first model's thought signatures (gemini_chat's
model_parts, as for calls the loop makes itself). A question whose first request is in the reply cache for some model
goes to that model, since it costs nothing there. When no model has room it waits, up to WAIT, then fails as busy
(gemini_chat.RateLimited, "minute"), or at once as "day" when every model's day is used.

MEMBERS lists the models in the order that breaks ties; MODEL_POOL (model ids, comma-separated) overrides which are
on. Gemma 4 and Groq's GPT-OSS 120B are listed but off: one Cortex request is about 10,600 input tokens (2026-12-21),
and they allow 16K and 8K a minute.
"""

import json
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import gemini_chat

PACIFIC = ZoneInfo("America/Los_Angeles")


@dataclass(frozen=True)
class Limits:
    """Free-tier limits: requests a minute, input tokens a minute, requests a day."""
    rpm: int
    tpm: int
    rpd: int


@dataclass(frozen=True)
class Member:
    id: str
    label: str
    limits: Limits
    backend: str = "gemini"
    on: bool = True


# The user's AI Studio limits for each model (2026-12-21)
MEMBERS = (
    Member("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite", Limits(15, 250_000, 500)),
    Member("gemini-3.1-flash-lite", "Gemini 3.1 Flash-Lite", Limits(15, 250_000, 500)),
    Member("gemma-4-31b-it", "Gemma 4 31B", Limits(30, 16_000, 14_400), on=False),
    Member("gemma-4-26b-a4b-it", "Gemma 4 26B", Limits(30, 16_000, 14_400), on=False),
    Member("openai/gpt-oss-120b", "GPT-OSS 120B (Groq)", Limits(10, 8_000, 100), backend="groq", on=False),
)
BACKENDS = {"gemini"}  # those built so far: a model on another can't be turned on yet
NAME, LABEL = "gemini-pool", "Gemini Flash-Lite"  # how runs and the page name the pool
SHARE = Limits(0.8, 0.9, 0.96)  # of each limit the pool uses: 12 of 15 a minute, 225K of 250K tokens, 480 of 500 a day


@dataclass(frozen=True)
class Cost:
    requests: float
    tokens: int


# A question's cost on the 10 compared questions (2026-12-21): 2.8 requests and 29,833 input tokens, each request
# about 10,600; rounded up
QUESTION = Cost(3, 33_000)
PER_REQUEST = 11_000


def pacific_day(now=None):
    """Today's date in California, where Google's daily counts start over at midnight."""
    return (now or datetime.now(timezone.utc)).astimezone(PACIFIC).date().isoformat()


def members(names=None):
    """The models on: MODEL_POOL's ids in its order, else MEMBERS's on."""
    names = names if names is not None else os.environ.get("MODEL_POOL", "")
    wanted = [n.strip() for n in names.split(",") if n.strip()]
    if not wanted:
        return [m for m in MEMBERS if m.on]
    known = {m.id: m for m in MEMBERS}
    unknown = [n for n in wanted if n not in known]
    if unknown:
        raise ValueError(f"MODEL_POOL names no model {unknown[0]!r}: use some of {', '.join(known)}.")
    return [known[n] for n in wanted]


@dataclass(frozen=True)
class Full:
    """Why a model, or the whole pool, can't take a request now: its minute is full ("minute", wait: seconds until a
    slot may free) or its day is used ("day")."""
    kind: str
    wait: float = 0.0


class Ticket:
    """A question's place on one model: the requests and tokens it still expects to use there, held until it ends."""

    def __init__(self, member, cost):
        self.member, self.requests, self.tokens = member, cost.requests, cost.tokens


class Quota:
    """One model's use of its limits (each a SHARE of Google's): its requests and input tokens in the last minute, its
    requests today (Pacific), Google's pause or day's end, and what the questions placed on it still hold."""

    def __init__(self, limits, clock=time.monotonic, day=pacific_day):
        self.caps = Limits(*(max(1, int(limit * share)) for limit, share in zip(
            (limits.rpm, limits.tpm, limits.rpd), (SHARE.rpm, SHARE.tpm, SHARE.rpd))))
        self.clock, self.day = clock, day
        self.sent = deque()  # [time, tokens] for each request of the last minute
        self.today, self.used, self.spent = day(), 0, False
        self.paused = None  # Google refused for the minute: no request before this time
        self.held = [0.0, 0]
        self.lock = threading.Lock()

    def _roll(self):
        now = self.clock()
        while self.sent and now - self.sent[0][0] >= 60:
            self.sent.popleft()
        if self.paused is not None and now >= self.paused:
            self.paused = None
        today = self.day()
        if today != self.today:
            self.today, self.used, self.spent = today, 0, False
        return now

    def _left(self, mine=(0.0, 0)):
        """Requests and tokens left this minute and requests left today, less what other questions hold."""
        others = (self.held[0] - mine[0], self.held[1] - mine[1])
        return (self.caps.rpm - len(self.sent) - others[0], self.caps.tpm - sum(t for _, t in self.sent) - others[1],
                self.caps.rpd - self.used - others[0])

    def _wait(self, now):
        return max(0.5, self.sent[0][0] + 60 - now) if self.sent else 1.0

    def room(self, cost):
        """How many questions of this cost it could start now."""
        with self.lock:
            self._roll()
            if self.paused is not None or self.spent:
                return 0.0
            requests, tokens, day = self._left()
            return max(0.0, min(requests / cost.requests, tokens / cost.tokens, day / cost.requests))

    def day_used(self):
        with self.lock:
            self._roll()
            return self.spent or self.used >= self.caps.rpd

    def wait(self):
        """Seconds until it may have room again."""
        with self.lock:
            now = self._roll()
            return max(0.5, self.paused - now) if self.paused is not None else self._wait(now)

    def hold(self, ticket):
        with self.lock:
            self.held[0] += ticket.requests
            self.held[1] += ticket.tokens

    def release(self, ticket):
        with self.lock:
            self.held[0] -= ticket.requests
            self.held[1] -= ticket.tokens
            ticket.requests, ticket.tokens = 0, 0

    def take(self, ticket, tokens):
        """One request of the ticket's question, counted if it can go now (an entry to settle with its real tokens),
        else Full. The question's own hold is room for it."""
        with self.lock:
            now = self._roll()
            mine = (min(ticket.requests, self.held[0]), min(ticket.tokens, self.held[1]))
            requests, budget, day = self._left(mine)
            if self.spent or day < 1:
                return Full("day")
            if self.paused is not None:
                return Full("minute", self.paused - now)
            if requests < 1 or budget < tokens:
                return Full("minute", self._wait(now))
            entry = [now, tokens]
            self.sent.append(entry)
            self.used += 1
            use = (min(1, ticket.requests), min(tokens, ticket.tokens))
            ticket.requests, ticket.tokens = ticket.requests - use[0], ticket.tokens - use[1]
            self.held = [self.held[0] - use[0], self.held[1] - use[1]]
            return entry

    def settle(self, entry, tokens):
        if tokens:
            with self.lock:
                entry[1] = tokens

    def pause(self, seconds):
        with self.lock:
            self.paused = self.clock() + seconds

    def spend(self):
        with self.lock:
            self._roll()
            self.spent = True

    def state(self):
        with self.lock:
            self._roll()
            return {"day": self.today, "used": self.used, "spent": self.spent}

    def restore(self, saved):
        with self.lock:
            self._roll()
            if saved.get("day") == self.today:
                self.used, self.spent = int(saved.get("used") or 0), bool(saved.get("spent"))


class Pool:
    """The models on (members()), a Quota each, and the reply cache their chats share. path: where the day's counts
    are saved, or None."""

    def __init__(self, models=None, cost=QUESTION, cache=None, path=None, clock=time.monotonic, day=pacific_day):
        self.members = list(models) if models is not None else members()
        if not self.members:
            raise ValueError("The model pool is empty.")
        off = [m.id for m in self.members if m.backend not in BACKENDS]
        if off:
            raise ValueError(f"No backend yet for {off[0]} ({next(m.backend for m in self.members if m.id == off[0])}).")
        self.quotas = {m.id: Quota(m.limits, clock, day) for m in self.members}
        self.cost = cost
        self.cache = cache if cache is not None else gemini_chat.ReplyCache()
        self.path = Path(path) if path else None
        self.lock, self.saving = threading.Lock(), threading.Lock()
        if self.path and self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
            except ValueError:
                saved = {}
            for model, state in saved.items():
                if model in self.quotas:
                    self.quotas[model].restore(state)

    def room(self, cost=None):
        """Each model's room, in questions, in the pool's order."""
        return {m.id: self.quotas[m.id].room(cost or self.cost) for m in self.members}

    def claim(self, exclude=(), cost=None):
        """A Ticket on the model with the most room for a question (ties: the order of the pool), or Full."""
        cost = cost or self.cost
        with self.lock:
            rooms = [(self.quotas[m.id].room(cost), -i, m) for i, m in enumerate(self.members) if m.id not in exclude]
            best = max(rooms, key=lambda r: r[:2], default=None)
            if best is None or best[0] < 1:
                return self.full(exclude)
            return self.place(best[2], cost)

    def place(self, member, cost=None):
        """A Ticket on this model, room or not: for a question whose requests are already in the reply cache."""
        ticket = Ticket(member, cost or self.cost)
        self.quotas[member.id].hold(ticket)
        return ticket

    def full(self, exclude=()):
        """Why no model can take a question: "day" when every model's day is used, else "minute"."""
        quotas = [self.quotas[m.id] for m in self.members if m.id not in exclude]
        if all(q.day_used() for q in quotas):
            return Full("day")
        return Full("minute", min(q.wait() for q in quotas if not q.day_used()))

    def release(self, ticket):
        self.quotas[ticket.member.id].release(ticket)

    def take(self, ticket, tokens=PER_REQUEST):
        got = self.quotas[ticket.member.id].take(ticket, tokens)
        if not isinstance(got, Full):
            self.save()
        return got

    def refused(self, member, error):
        """Google refused a request on this model (gemini_chat.RateLimited): its day is used, or it waits."""
        if error.kind == "day":
            self.quotas[member.id].spend()
        else:
            self.quotas[member.id].pause(error.retry_after or 60)
        self.save()

    def save(self):
        if not self.path:
            return
        with self.saving:
            state = {model: quota.state() for model, quota in self.quotas.items()}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(state, indent=1) + "\n", encoding="utf-8")
            os.replace(temporary, self.path)


_shared = []


def shared():
    """The process's pool, made the first time it's asked for, without saved counts: for ask.py and the scripts (the
    web app makes its own, saving them)."""
    if not _shared:
        _shared.append(Pool())
    return _shared[0]


class NoRoom(Exception):
    def __init__(self, full):
        super().__init__(full.kind)
        self.full = full


class PoolChat:
    """One conversation's chat on the pool (the module docstring), with a chat per model it has used (each keeps the
    parts its own model returned). make(member, gate): a model's chat, whose gate() it calls before a request goes out
    (not for a cached reply) and whose result it calls with the request's real input tokens."""

    WAIT = 70  # seconds a question waits for a model with room before it fails as busy: a minute and a margin
    SHORT = 10  # seconds a request waits for its own model's minute before the question moves to another model

    def __init__(self, pool, make=None, sleep=time.sleep, clock=time.monotonic):
        self.pool, self.sleep, self.clock = pool, sleep, clock
        self.make = make or (lambda member, gate: gemini_chat.GeminiChat(cache=pool.cache, gate=gate))
        self.chats, self.ticket, self.fresh = {}, None, False

    def claim(self):
        """Place the next question: a Ticket, or Full when no model has room now. The web app's worker calls it before
        a question starts; a question asked without it (ask.py, the scripts) claims at its first request."""
        self.release()
        got = self.pool.claim()
        if isinstance(got, Ticket):
            self.ticket, self.fresh = got, True
        return got

    def release(self):
        """The question has ended: what it still held goes back to its model."""
        if self.ticket is not None:
            self.pool.release(self.ticket)
            self.ticket = None

    def chat(self, member):
        if member.id not in self.chats:
            self.chats[member.id] = self.make(member, lambda: self.gate(member))
        return self.chats[member.id]

    def gate(self, member):
        entry = self.pool.take(self.ticket)
        if isinstance(entry, Full):
            raise NoRoom(entry)
        return lambda tokens: self.pool.quotas[member.id].settle(entry, tokens)

    def __call__(self, messages, model=None, think=True, seed=0, tools=()):
        if self.ticket is None:
            self.wait_for_room(self.clock())
        if self.fresh:
            self.fresh = False
            self.prefer_cached(messages, think, seed, tools)
        since = None
        while True:
            member = self.ticket.member
            try:
                return self.chat(member)(messages, model=member.id, think=think, seed=seed, tools=tools)
            except NoRoom as e:
                why = e.full
            except gemini_chat.RateLimited as e:
                self.pool.refused(member, e)
                why = Full("day" if e.kind == "day" else "minute", e.retry_after or 60)
            since = since or self.clock()
            self.move(why, since)

    def prefer_cached(self, messages, think, seed, tools):
        def cached(member):
            body = self.chat(member).request(messages, think, seed, tools)
            return self.pool.cache.key(f"models/{member.id}:generateContent", body) in self.pool.cache
        if cached(self.ticket.member):
            return
        found = next((m for m in self.pool.members if m is not self.ticket.member and cached(m)), None)
        if found:
            self.switch(self.pool.place(found, Cost(self.ticket.requests, self.ticket.tokens)))

    def switch(self, ticket):
        self.pool.release(self.ticket)
        self.ticket = ticket

    def move(self, why, since):
        """The question's model can't take its next request: wait a little for that model, else move to another with
        room, else wait for any, up to WAIT, then raise RateLimited."""
        if why.kind == "minute" and why.wait <= self.SHORT:
            self.sleep(why.wait)
            return
        rest = Cost(max(1, self.ticket.requests), max(PER_REQUEST, self.ticket.tokens))
        got = self.pool.claim(exclude={self.ticket.member.id}, cost=rest)
        if isinstance(got, Ticket):
            self.switch(got)
            return
        self.wait_for_room(since, rest)

    def wait_for_room(self, since, cost=None):
        """Wait for any model to have room for the question, up to WAIT from since, then raise RateLimited."""
        while True:
            got = self.pool.claim(cost=cost)
            if isinstance(got, Ticket):
                if self.ticket is None:
                    self.ticket = got
                else:
                    self.switch(got)
                return
            left = self.WAIT - (self.clock() - since)
            if got.kind == "day" or left <= 0:
                raise gemini_chat.RateLimited(f"every model in the pool is out for the {got.kind}", kind=got.kind,
                                              retry_after=got.wait or None)
            self.sleep(min(max(1.0, got.wait), left))

    def describe(self):
        """How the backend asks, for a run's header."""
        return {"backend": "gemini-pool", "models": [m.id for m in self.pool.members],
                "share": [SHARE.rpm, SHARE.tpm, SHARE.rpd], "api": gemini_chat.API}

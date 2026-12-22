"""The owner's private page at /dev: every question the live app answered, and what the agent did for each, read from the
transcripts (runner.LiveState). It's on only when DEV_PASSWORD is set, and nothing on the public page links to it.

Routes:
    GET  /dev                            the page, which holds no questions itself
    POST /api/dev/login                  {"password"}: sets the cookie the two routes below need
    GET  /api/dev/questions              every question, newest first
    GET  /api/dev/conversations/{id}     one conversation, each turn as the events the Debug panel draws (events.py)

The cookie is an expiry time signed with the password, so nothing is stored, a restart keeps it, and a new password ends
every login.
"""

import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timezone

from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import events

COOKIE = "cortex_dev"
DAYS = 90
SHORTEST = 12  # characters: the page is on the public internet
WRONG_GUESSES = 20  # an hour, from everyone together: an address can be faked, so they aren't counted by visitor
NAME = re.compile(r"\d{8}T\d{6}Z-\d{3,}")  # a transcript's name (runner.Live.state), so an id can't be a path


class Login(BaseModel):
    password: str = Field(max_length=200)


def sign(password, expires):
    return hmac.new(password.encode(), f"cortex-dev:{expires}".encode(), hashlib.sha256).hexdigest()


def token(password, now):
    expires = int(now) + DAYS * 86400
    return f"{expires}.{sign(password, expires)}"


def valid(password, cookie, now):
    expires, _, signature = (cookie or "").partition(".")
    if not re.fullmatch(r"[0-9]{1,12}", expires):
        return False
    return hmac.compare_digest(sign(password, expires).encode(), signature.encode()) and int(expires) > now


def read(path):
    """A transcript's turns. One being rewritten right now can end mid-line: that line is left out."""
    found = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return found


def asked(trace, path):
    """When a question was asked, and whether that's only the latest it can have been: transcripts from before
    2026-12-22 have no time of their own, so theirs is when the file was last written."""
    if trace.get("asked_at"):
        return {"asked_at": trace["asked_at"], "approximate": False}
    written = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    return {"asked_at": written.isoformat(timespec="seconds"), "approximate": True}


def flags(steps, answer):
    """What went wrong or was caught on the way, in short: {"kind": "failed", "check" or "note", "text"}."""
    found = []
    if answer["problem"]:
        found.append({"kind": "failed", "text": "No answer"})
    for step in steps:
        for check in step["all_checks"]:
            if not str(check["action"] or "").startswith("kept the answer"):
                found.append({"kind": "check", "text": check["check"]})
        for call in step["calls"]:
            if call["refusal"]:
                found.append({"kind": "check", "text": call["refusal"]["check"].split(":")[0]})
            elif call["result"]["kind"] == "error":
                found.append({"kind": "check", "text": "Failed lookup"})
    if answer["notes"]:
        found.append({"kind": "note", "text": "Unconfirmed"})
    return [f for i, f in enumerate(found) if f not in found[:i]]


def turn(trace, path):
    """One question: its line in the list, and the events that draw it."""
    steps = [events.step(s) for s in trace.get("steps", [])]
    answer = events.answer(trace)
    taken = trace.get("settled")
    shown = [events.settled(trace["question"], taken.get("text"), taken.get("how"))] if taken else []
    summary = {"conversation": path.stem, "turn": trace.get("turn", 1), "question": trace["question"],
               **asked(trace, path), "outcome": answer["outcome"], "flags": flags(steps, answer),
               "models": list(dict.fromkeys(s["model"] or trace.get("model") for s in steps)),
               "steps": answer["steps"],
               "seconds": round((trace.get("model_seconds") or 0) + (trace.get("tool_seconds") or 0), 1)}
    return events.redact(summary), [*shown, events.examples(trace.get("examples")), *steps, answer]


class Transcripts:
    """The live app's transcripts, in one folder. Each file's lines for the list are kept until the file changes."""

    def __init__(self, folder):
        self.folder, self.kept = folder, {}

    def questions(self):
        found, kept = [], {}
        for path in self.folder.glob("*.jsonl"):
            if not NAME.fullmatch(path.stem):
                continue
            stat = path.stat()
            key = (path.stem, stat.st_mtime_ns, stat.st_size)
            kept[key] = self.kept.get(key) or [turn(t, path)[0] for t in read(path)]
            found += kept[key]
        self.kept = kept
        return sorted(found, key=lambda q: (q["asked_at"], q["conversation"], q["turn"]), reverse=True)

    def conversation(self, name):
        """A conversation's turns in order, or None when there's no such one."""
        path = self.folder / f"{name}.jsonl"
        if not NAME.fullmatch(name) or not path.exists():
            return None
        traces = read(path)
        found = []
        for trace in traces:
            summary, shown = turn(trace, path)
            found.append({**summary, "events": shown, "cards": events.redact(trace.get("shown"))})
        return {"id": name, "database": (traces[0].get("snapshot") or {}).get("file") if traces else None, "turns": found}


def add(app, folder, password, static, limiter, clock=time.time):
    """Adds the page and its routes to the app. limiter: main.Limiter, for wrong passwords."""
    transcripts = Transcripts(folder)

    def private(request, response):
        response.headers["Cache-Control"] = "no-store"
        if not valid(password, request.cookies.get(COOKIE), clock()):
            raise HTTPException(401, "Log in first.")

    @app.get("/dev")
    def page():
        return FileResponse(static / "dev.html", headers={"X-Robots-Tag": "noindex", "X-Frame-Options": "DENY"})

    @app.post("/api/dev/login")
    def login(body: Login, request: Request, response: Response):
        if not limiter.allow("dev"):
            raise HTTPException(429, "Too many wrong passwords. Try again in an hour.")
        if not hmac.compare_digest(body.password.encode(), password.encode()):
            raise HTTPException(401, "That's not the password.")
        limiter.refund("dev")
        https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        response.set_cookie(COOKIE, token(password, clock()), max_age=DAYS * 86400, path="/api/dev", secure=https,
                            httponly=True, samesite="strict")
        return {"ok": True}

    @app.get("/api/dev/questions")
    def questions(request: Request, response: Response):
        private(request, response)
        return {"questions": transcripts.questions()}

    @app.get("/api/dev/conversations/{name}")
    def conversation(name: str, request: Request, response: Response):
        private(request, response)
        found = transcripts.conversation(name)
        if found is None:
            raise HTTPException(404, "No such conversation.")
        return found

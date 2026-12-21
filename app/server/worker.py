"""Worker threads answering questions in the order they came, several at once (2026-12-21; a conversation still asks one
at a time), a queue for those waiting, and the conversations they belong to.

The question at the head of the line starts when a worker is free and its model has room for it (the agent's claim:
the model pool's, pool.py), so the questions answered at once never overbook a model's minute. Until then it waits,
and hears so, up to WAIT_FOR_MODEL seconds, then ends with the busy message; or at once with the come-back-tomorrow
one when every model's day is used. A job keeps every event it sent, numbered, so a page that reconnects gets what it
missed (the event stream's Last-Event-ID). A waiting job hears its position whenever it changes.
"""

import collections
import secrets
import threading
import time
import traceback

import events
import replay

MAX_WAITING = 20
CONVERSATIONS = 300  # a page opens one at its first question; the oldest idle one makes room past this
IDLE_SECONDS = 30 * 60
JOB_SECONDS = 10 * 60  # how long a finished job's events are kept for a page to read
WORKERS = 4  # questions answered at once: two free models at 12 requests a minute take about 8 questions a minute
WAIT_FOR_MODEL = 70  # seconds the head of the line waits for a model with room before it's told the site is busy:
# a minute, the longest any model's minute holds its room, and a margin


class Full(RuntimeError):
    pass


class Busy(RuntimeError):
    pass


class Job:
    def __init__(self, session, question, debug=False):
        self.id, self.session, self.question = secrets.token_urlsafe(12), session, question
        self.debug = debug  # asked with the Debug switch on: the agent streams its thinking (runner.Agent.chat)
        self.events, self.finished, self.ended = [], False, None
        self.position, self.waiting_since = None, None
        self.changed = threading.Condition()

    def emit(self, event):
        with self.changed:
            self.events.append(event)
            self.changed.notify_all()

    def finish(self):
        with self.changed:
            self.events.append({"type": "done"})
            self.finished, self.ended = True, time.monotonic()
            self.changed.notify_all()

    def wait(self, after, timeout):
        """The events from number after on, waiting up to timeout seconds for one; and whether the job has finished."""
        with self.changed:
            if len(self.events) <= after and not self.finished:
                self.changed.wait(timeout)
            return list(enumerate(self.events))[after:], self.finished


class Session:
    """A conversation: its agent, whether a question of it is waiting or running, and when it was last used."""

    def __init__(self, agent):
        self.id, self.agent, self.busy, self.used = secrets.token_urlsafe(16), agent, False, time.monotonic()


class Worker:
    def __init__(self, make_agent, max_waiting=MAX_WAITING, conversations=CONVERSATIONS, idle=IDLE_SECONDS,
                 clock=time.monotonic, workers=WORKERS, wait_for_model=WAIT_FOR_MODEL, poll=1.0):
        self.make_agent, self.max_waiting, self.max_conversations, self.idle, self.clock = (
            make_agent, max_waiting, conversations, idle, clock)
        self.workers, self.wait_for_model, self.poll = workers, wait_for_model, poll  # poll: seconds between looks at
        # a waiting head's model, in real time (app/dev/simulate_burst.py runs a faster clock)
        self.sessions, self.jobs, self.waiting = {}, {}, collections.deque()
        self.lock = threading.Condition()
        self.threads, self.running = [], set()

    # Conversations

    def open(self, **options):
        with self.lock:
            self.sweep()
            if len(self.sessions) >= self.max_conversations:
                idle = [s for s in self.sessions.values() if not s.busy]
                if not idle:
                    raise Full("Too many conversations are open. Try again in a few minutes.")
                del self.sessions[min(idle, key=lambda s: s.used).id]
        session = Session(self.make_agent(**options))
        session.used = self.clock()
        with self.lock:
            self.sessions[session.id] = session
        return session

    def sweep(self):
        now = self.clock()
        for sid in [s.id for s in self.sessions.values() if not s.busy and now - s.used > self.idle]:
            del self.sessions[sid]
        for jid in [j.id for j in self.jobs.values() if j.finished and time.monotonic() - j.ended > JOB_SECONDS]:
            del self.jobs[jid]

    # Jobs

    def submit(self, session_id, question, debug=False):
        with self.lock:
            session = self.sessions.get(session_id)
            if session is None:
                raise KeyError(session_id)
            if session.busy:
                raise Busy("This conversation is already answering a question.")
            if len(self.waiting) >= self.max_waiting:
                raise Full("The queue is full. Try again in a few minutes.")
            session.busy, session.used = True, self.clock()
            job = Job(session, question, debug)
            self.jobs[job.id] = job
            self.waiting.append(job)
            self.positions()
            self.lock.notify_all()
            return job

    def positions(self):
        """Tell each waiting job its position, when it has changed (1: next)."""
        for i, job in enumerate(self.waiting, start=1):
            if job.position != i:
                job.position = i
                job.emit({"type": "queued", "position": i, "ahead": i - 1 + len(self.running)})

    def figures(self, job):
        """The answer's stat cards, after the answer, so they never delay it. A card that fails is left out."""
        build = getattr(job.session.agent, "figures", None)
        if build is None:
            return
        try:
            cards = build()
        except Exception:
            traceback.print_exc()
            return
        if cards:
            job.emit(events.figures(cards))
            tell = getattr(job.session.agent, "shown", None)
            if tell is not None:
                try:
                    tell(cards)  # after the page has them: the line is for the next question
                except Exception:
                    traceback.print_exc()

    def job(self, job_id):
        with self.lock:
            return self.jobs.get(job_id)

    def start(self):
        for n in range(self.workers):
            self.threads.append(threading.Thread(target=self.loop, name=f"agent-worker-{n + 1}", daemon=True))
            self.threads[-1].start()
        return self

    def loop(self):
        while True:
            self.run_next(block=True)

    def next_job(self, block):
        """The head of the line once it can start, or None (without block) when none can now. A head whose model has
        no room waits, up to wait_for_model seconds, then ends with the busy message, or at once with tomorrow's."""
        with self.lock:
            while True:
                if not self.waiting:
                    if not block:
                        return None
                    self.lock.wait()
                    continue
                job = self.waiting[0]
                full = self.room(job)
                if full is None:
                    self.waiting.popleft()
                    self.running.add(job)
                    job.position = 0
                    self.positions()
                    return job
                now = self.clock()
                if job.waiting_since is None:
                    job.waiting_since = now
                    job.emit(events.waiting())
                if full.kind == "day" or now - job.waiting_since >= self.wait_for_model:
                    self.waiting.popleft()
                    self.positions()
                    job.session.busy = False
                    job.emit(events.unplaced(full.kind))
                    job.finish()
                    continue
                if not block:
                    return None
                self.lock.wait(timeout=self.poll)  # a model's minute frees with time, and an ending question notifies

    @staticmethod
    def room(job):
        """None when the job's model has room for it now (claimed), else why not (pool.Full)."""
        claim = getattr(job.session.agent, "claim", None)
        got = claim() if claim else True
        return None if got is True else got

    def run_next(self, block=False):
        """Run the next job that can start. Without block, return False at once if there's none."""
        job = self.next_job(block)
        if job is None:
            return False
        try:
            job.emit({"type": "started"})
            job.emit(job.session.agent.ask(job.question, job.emit, **({"debug": True} if job.debug else {})))
            self.figures(job)
        except LookupError as e:  # no recording, in replay mode
            job.emit(events.error(e.args[0] if e.args else "Not found."))
        except replay.Mismatch as e:
            job.emit(events.error(f"The recording doesn't match the current agent: {e}. The conversation starts over."))
        except Exception as e:
            traceback.print_exc()
            job.emit(events.error(f"The agent stopped with an error: {type(e).__name__}: {e}. The conversation"
                                  " starts over."))
        finally:
            with self.lock:
                self.running.discard(job)
                job.session.busy, job.session.used = False, self.clock()
                self.lock.notify_all()
            job.finish()
        return True


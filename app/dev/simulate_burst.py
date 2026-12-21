"""Simulate visitors asking at once (2026-12-21): when each gets an answer, and from which model, through the web app's
real worker, model pool and quotas (worker.py, pool.py), next to the design before them: one worker thread and one
model behind a pacer that refused any request it would hold more than 40 s (gemini_chat.Pacer at d26f8ab, copied here
as BeforePacer). No model is asked: each question replays one measured in the provider comparison
(data/experiments/20261221-pool-models), its model seconds per request and its tool seconds, then half a second for
the cards, on a clock running SCALE times real time.

    py -3.14 app/dev/simulate_burst.py [--people 5 20] [--scale 20]

Writes eval/results/20261221-burst-simulation.md."""

import argparse
import json
import sys
import threading
import time
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "app" / "server"))
import gemini_chat  # noqa: E402
import pool  # noqa: E402
import worker as workers  # noqa: E402

RUN = ROOT / "data" / "experiments" / "20261221-pool-models" / "gemini-3.5-flash-lite.jsonl"
STRONG_RUN = ROOT / "data" / "experiments" / "20261221-strong-models"  # the strongest models, 3 questions each
OUT = ROOT / "eval" / "results" / "20261221-burst-simulation.md"
CARDS = 0.5


class Clock:
    def __init__(self, scale):
        self.scale, self.start = scale, time.monotonic()

    def now(self):
        return (time.monotonic() - self.start) * self.scale

    def sleep(self, seconds):
        time.sleep(max(0.0, seconds) / self.scale)


class Measured:
    """Each strongest model's requests as measured on 2026-12-21, given back in turn: the seconds each took, or None
    for a 503 (overloaded). A model not measured answers as the question's own replay says."""

    def __init__(self):
        self.lock, self.outcomes, self.next = threading.Lock(), {}, {}
        for path in STRONG_RUN.glob("*.jsonl"):
            got = []
            for trace in map(json.loads, path.read_text(encoding="utf-8").splitlines()):
                got += [s["seconds"] for s in trace["steps"]] or [None]  # a question with no step ended on a 503
            self.outcomes[path.stem], self.next[path.stem] = got, 0

    def take(self, model):
        with self.lock:
            if model not in self.outcomes:
                return False
            got = self.outcomes[model][self.next[model] % len(self.outcomes[model])]
            self.next[model] += 1
            return got


MEASURED = None


def measured():
    """Each measured question as (model seconds of each request, tool seconds)."""
    rows = [json.loads(line) for line in RUN.read_text(encoding="utf-8").splitlines()]
    return [([s["seconds"] for s in r["steps"]], r.get("tool_seconds") or 0.0) for r in rows]


class BeforePacer:
    """At most 12 requests in any 60 s for the whole site; a request it would hold more than 40 s is refused."""

    def __init__(self, clock, rpm=12, most=40):
        self.clock, self.rpm, self.most, self.sent, self.lock = clock, rpm, most, [], threading.Lock()

    def wait(self):
        with self.lock:
            now = self.clock.now()
            self.sent = [t for t in self.sent if now - t < 60]
            delay = 0.0 if len(self.sent) < self.rpm else 60 - (now - self.sent[len(self.sent) - self.rpm])
            if delay > self.most:
                raise gemini_chat.RateLimited(f"more than {self.rpm} requests a minute")
            self.sent.append(now + delay)
        if delay > 0:
            self.clock.sleep(delay)


class Visitor:
    """One conversation asking one measured question."""

    def __init__(self, clock, question):
        self.clock, (self.steps, self.tools) = clock, question
        self.models, self.outcome = [], None

    def ask(self, question, emit):
        try:
            for n, seconds in enumerate(self.steps):
                self.models.append(self.request(seconds))
                if n < len(self.steps) - 1:
                    self.clock.sleep(self.tools / max(1, len(self.steps) - 1))
            self.clock.sleep(CARDS)
            self.outcome = "answered"
        except gemini_chat.RateLimited as e:
            self.outcome = "tomorrow" if e.kind == "day" else "busy"
        finally:
            self.done()
        return {"type": "answer", "text": self.outcome}

    def done(self):
        pass


class BeforeVisitor(Visitor):
    def __init__(self, clock, question, pacer):
        super().__init__(clock, question)
        self.pacer = pacer

    def request(self, seconds):
        self.pacer.wait()
        self.clock.sleep(seconds)
        return "gemini-3.5-flash-lite"


class PoolVisitor(Visitor):
    def __init__(self, clock, question, models):
        super().__init__(clock, question)
        self.chat = pool.PoolChat(models, make=self.model_chat, sleep=clock.sleep, clock=clock.now)

    def model_chat(self, member, gate):
        clock = self.clock

        class Replayed:
            def request(self, messages, think, seed, tools):
                return {"conversation": id(self)}  # never in the cache

            def __call__(self, messages, model, think=True, seed=0, tools=()):
                settle = gate()
                seconds = MEASURED.take(model)
                if seconds is None:  # overloaded: Google's 503 comes back in about 2 s
                    clock.sleep(2)
                    raise urllib.error.URLError("Gemini API 503: high demand")
                if seconds is False:
                    seconds = messages[-1]["seconds"]
                elif member.timeout is not None and seconds > member.timeout:  # the pool's guard cuts it off
                    clock.sleep(member.timeout)
                    raise urllib.error.URLError("timed out")
                clock.sleep(seconds)
                settle(11_000)
                return {"model": model}
        return Replayed()

    def claim(self):
        got = self.chat.claim()
        return got if isinstance(got, pool.Full) else True

    def request(self, seconds):
        return self.chat([{"role": "user", "content": "q", "seconds": seconds}])["model"]

    def done(self):
        self.chat.release()


FLASH_LITE = [m for m in pool.MEMBERS if m.on and m.id.endswith("flash-lite")]


def run(people, design, scale, questions, one_by_one=False):
    """Each person's (seconds until their answer or refusal, outcome, models), all asking at time 0; or, one_by_one,
    each asking when the one before has its answer, timed from their own question. design: before (one worker and the
    old pacer), after (the pool, strongest first) or flashlite (the pool with the Flash-Lite models only)."""
    clock = Clock(scale)
    visitors = []

    def make(**_):
        question = questions[len(visitors) % len(questions)]
        visitors.append(BeforeVisitor(clock, question, pacer) if design == "before" else
                        PoolVisitor(clock, question, models))
        return visitors[-1]
    if design == "before":
        pacer = BeforePacer(clock)
        queue = workers.Worker(make, workers=1, clock=clock.now, poll=0.05)
    else:
        models = pool.Pool(FLASH_LITE if design == "flashlite" else None, clock=clock.now)
        queue = workers.Worker(make, clock=clock.now, poll=0.05)
    queue.start()
    jobs, ended = [], {}
    if one_by_one:
        for n in range(people):
            asked = clock.now()
            jobs.append(queue.submit(queue.open().id, f"question {n + 1}"))
            while not jobs[-1].finished:
                time.sleep(0.005)
            ended[n] = clock.now() - asked
    else:
        jobs = [queue.submit(queue.open().id, f"question {n + 1}") for n in range(people)]
    while len(ended) < len(jobs):
        for n, job in enumerate(jobs):
            if n not in ended and job.finished:
                ended[n] = clock.now()
        time.sleep(0.005)
    rows = []
    for n, job in enumerate(jobs):
        visitor = visitors[n]
        error = next((e["message"] for e in job.events if e["type"] == "error"), None)
        outcome = visitor.outcome or ("busy" if error else "?")
        rows.append((ended[n], outcome, visitor.models))
    return rows


LABELS = {m.id: m.label.replace("Gemini ", "") for m in pool.MEMBERS}


def cell(row):
    seconds, outcome, models = row
    if outcome != "answered":
        return f"{outcome} at {seconds:.0f} s"
    names = list(dict.fromkeys(LABELS.get(m, m) for m in models))
    return f"{seconds:.0f} s ({' then '.join(names)})"


def page(results, alone, scale):
    lines = ["# Visitors asking at once: a simulation (2026-12-21)", "",
             "The real worker, model pool and quotas (worker.py, pool.py) with every model call replaced by a replay of"
             " one measured (app/dev/simulate_burst.py, a clock at"
             f" {scale}x). Each question replays one gemini-3.5-flash-lite answered in the provider comparison: its"
             " requests, their model seconds and its tool seconds, plus half a second for the cards. A request on one"
             " of the strongest models replays that model's own requests from 2026-12-21 in turn"
             " (data/experiments/20261221-strong-models): Gemini 3 Flash answered each in 2 to 10 s, while Hydrogen,"
             " Helium and 3.8 Flash mostly took far longer and 3.6 Flash refused (503); a request over the pool's"
             f" {pool.STRONG_TIMEOUT} s timeout is cut off there and the question moves on. Before: one worker and"
             " one model behind the pacer of d26f8ab (12 requests a minute, refusing a wait over 40 s). After: 4"
             " workers and the pool, strongest first. A time is seconds until the answer, with the models that"
             " answered. The questions were measured on the developer's PC: on Fly each takes a few seconds longer.", "",
             "## One visitor, one question after another", "",
             "Each question asked when the one before has its answer, timed from its own question: the pool, against"
             " the same questions on the two Flash-Lite models alone.", "",
             "| Question | Pool, strongest first | Flash-Lite alone |", "|---|---|---|"]
    lines += [f"| {n} | {cell(a)} | {cell(b)} |" for n, (a, b) in enumerate(zip(*alone), 1)]
    lines.append("")
    for people, (before, after) in results.items():
        answered = [sum(r[1] == "answered" for r in rows) for rows in (before, after)]
        lines += [f"## {people} people", "",
                  f"Answered: {answered[0]} of {people} before, {answered[1]} of {people} after. The last answer:"
                  f" {max((r[0] for r in before if r[1] == 'answered'), default=0):.0f} s before,"
                  f" {max((r[0] for r in after if r[1] == 'answered'), default=0):.0f} s after.", "",
                  "| Person | Before | After |", "|---|---|---|"]
        lines += [f"| {n} | {cell(b)} | {cell(a)} |" for n, (b, a) in enumerate(zip(before, after), 1)]
        lines.append("")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--people", nargs="+", type=int, default=[5, 20])
    parser.add_argument("--scale", type=float, default=20)
    args = parser.parse_args(argv)
    global MEASURED
    MEASURED = Measured()
    questions = measured()
    alone = (run(10, "after", args.scale, questions, one_by_one=True),
             run(10, "flashlite", args.scale, questions, one_by_one=True))
    MEASURED.next = dict.fromkeys(MEASURED.next, 0)  # each burst starts from the first measured request again
    results = {}
    for n in args.people:
        MEASURED.next = dict.fromkeys(MEASURED.next, 0)
        results[n] = (run(n, "before", args.scale, questions), run(n, "after", args.scale, questions))
    text = page(results, alone, args.scale)
    OUT.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()

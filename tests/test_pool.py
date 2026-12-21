import functools
import json
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
import gemini_chat  # noqa: E402
import pool  # noqa: E402

A = pool.Member("model-a", "A", pool.Limits(15, 250_000, 500))
B = pool.Member("model-b", "B", pool.Limits(15, 250_000, 500))
S1 = pool.Member("strong-1", "S1", pool.STRONG, timeout=12)  # first in line, with a timeout, as the strongest are
S2 = pool.Member("strong-2", "S2", pool.STRONG, timeout=12)
OVERLOADED = urllib.error.URLError("Gemini API 503: This model is currently experiencing high demand.")
FREE = pool.Cost(0, 0)  # a ticket holding nothing: each request is checked against the room left


class World:
    """A fake clock and Pacific day, sleeps that move the clock (and run a hook once), the requests each model
    answered, and Google's refusals queued by model."""

    def __init__(self):
        self.now, self.day, self.slept, self.asked, self.refusals, self.hook = 0.0, "2026-12-21", [], [], {}, None

    def clock(self):
        return self.now

    def today(self):
        return self.day

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds
        if self.hook:
            hook, self.hook = self.hook, None
            hook()

    def pool(self, models=(A, B), **options):
        return pool.Pool(list(models), clock=self.clock, day=self.today, **options)

    def chat(self, models):
        return pool.PoolChat(models, make=lambda member, gate: FakeChat(gate, self), sleep=self.sleep, clock=self.clock)


class FakeChat:
    """A model's chat as the pool sees one: each request passes its gate, as GeminiChat's does on a cache miss, then
    is refused if Google's refusal is queued for that model, else answered."""

    def __init__(self, gate, world):
        self.gate, self.world = gate, world

    def request(self, messages, think, seed, tools):
        return {"messages": messages}

    def __call__(self, messages, model, think=True, seed=0, tools=()):
        settle = self.gate()
        if model in self.world.refusals:
            raise self.world.refusals.pop(model)
        settle(11_000)
        self.world.asked.append(model)
        return {"message": {"role": "assistant", "content": "ok", "tool_calls": []}, "model": model}


class SlowChat(FakeChat):
    """A FakeChat whose models take the seconds given to answer."""

    def __init__(self, gate, world, seconds):
        super().__init__(gate, world)
        self.seconds = seconds

    def __call__(self, messages, model, think=True, seed=0, tools=()):
        self.world.now += self.seconds.get(model, 1)
        return super().__call__(messages, model, think, seed, tools)


QUESTION = [{"role": "user", "content": "who won worlds 2024?"}]


class QuotaTest(unittest.TestCase):
    def setUp(self):
        self.world = World()
        self.quota = pool.Quota(A.limits, self.world.clock, self.world.today)

    def test_caps_are_a_share_of_each_limit(self):
        self.assertEqual(self.quota.caps, pool.Limits(12, 225_000, 480))

    def test_a_minute_frees_sixty_seconds_after_its_requests(self):
        ticket = pool.Ticket(A, FREE)
        for _ in range(12):
            self.assertNotIsInstance(self.quota.take(ticket, 11_000), pool.Full)
        self.assertEqual(self.quota.take(ticket, 11_000), pool.Full("minute", 60))
        self.world.now = 60
        self.assertNotIsInstance(self.quota.take(ticket, 11_000), pool.Full)

    def test_tokens_a_minute_count_too(self):
        ticket = pool.Ticket(A, FREE)
        entry = self.quota.take(ticket, 11_000)
        self.quota.settle(entry, 220_000)  # the request was far bigger than its estimate
        self.assertEqual(self.quota.take(ticket, 11_000).kind, "minute")

    def test_the_day_ends_at_its_cap_and_starts_over_on_a_new_pacific_day(self):
        self.quota.restore({"day": "2026-12-21", "used": 479})
        ticket = pool.Ticket(A, FREE)
        self.assertNotIsInstance(self.quota.take(ticket, 11_000), pool.Full)
        self.assertEqual(self.quota.take(ticket, 11_000), pool.Full("day"))
        self.world.day = "2026-12-22"
        self.assertNotIsInstance(self.quota.take(ticket, 11_000), pool.Full)

    def test_googles_pause_and_googles_day(self):
        self.quota.pause(30)
        self.assertEqual(self.quota.room(pool.QUESTION), 0)
        self.assertEqual(self.quota.take(pool.Ticket(A, FREE), 11_000), pool.Full("minute", 30))
        self.world.now = 30
        self.assertEqual(self.quota.room(pool.QUESTION), 4)
        self.quota.spend()
        self.assertTrue(self.quota.day_used())
        self.world.day = "2026-12-22"
        self.assertFalse(self.quota.day_used())

    def test_a_questions_own_hold_is_room_for_it(self):
        for _ in range(4):
            mine = pool.Ticket(A, pool.QUESTION)
            self.quota.hold(mine)
        self.assertEqual(self.quota.room(pool.QUESTION), 0)  # four questions hold the minute's 12
        for _ in range(3):
            self.assertNotIsInstance(self.quota.take(mine, 11_000), pool.Full)
        self.assertEqual(self.quota.take(mine, 11_000).kind, "minute")  # a 4th request is past what it held


class PacificDayTest(unittest.TestCase):
    def test_the_day_turns_at_midnight_in_california(self):
        utc = timezone.utc
        self.assertEqual(pool.pacific_day(datetime(2026, 12, 22, 7, 59, tzinfo=utc)), "2026-12-21")
        self.assertEqual(pool.pacific_day(datetime(2026, 12, 22, 8, 0, tzinfo=utc)), "2026-12-22")
        self.assertEqual(pool.pacific_day(datetime(2026, 7, 1, 6, 59, tzinfo=utc)), "2026-06-30")  # daylight time
        self.assertEqual(pool.pacific_day(datetime(2026, 7, 1, 7, 0, tzinfo=utc)), "2026-07-01")


class PoolTest(unittest.TestCase):
    def setUp(self):
        self.world = World()
        self.pool = self.world.pool()

    def test_questions_go_to_the_first_model_in_line_with_room(self):
        placed = [self.pool.claim().member.id for _ in range(8)]
        self.assertEqual(placed, ["model-a"] * 4 + ["model-b"] * 4)  # model-a's minute holds 4 questions
        self.assertEqual(self.pool.claim(), pool.Full("minute", 1.0))  # every minute is held

    def test_a_model_whose_day_is_used_is_passed_over(self):
        self.pool.quotas["model-a"].spend()
        self.assertEqual(self.pool.claim().member.id, "model-b")

    def test_a_question_that_ends_gives_back_what_it_didnt_use(self):
        ticket = self.pool.claim()
        self.pool.take(ticket)
        self.pool.release(ticket)
        self.assertAlmostEqual(self.pool.room()["model-a"], 11 / 3)

    def test_the_days_counts_survive_a_restart_on_the_same_day(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "usage.json"
            first = self.world.pool(path=path)
            ticket = first.claim()
            first.take(ticket)
            first.take(ticket)
            self.assertEqual(json.loads(path.read_text())["model-a"], {"day": "2026-12-21", "used": 2, "spent": False})
            self.assertEqual(self.world.pool(path=path).quotas["model-a"].used, 2)
            self.world.day = "2026-12-22"
            self.assertEqual(self.world.pool(path=path).quotas["model-a"].used, 0)

    def test_full_says_day_only_when_every_models_day_is_used(self):
        self.pool.quotas["model-a"].spend()
        self.assertEqual(self.pool.claim().member.id, "model-b")
        self.pool.quotas["model-b"].spend()
        self.assertEqual(self.pool.claim(), pool.Full("day"))

    def test_only_built_backends_can_be_on(self):
        with self.assertRaises(ValueError):
            pool.Pool([pool.MEMBERS[-1]])
        with self.assertRaises(ValueError):
            pool.members("model-x")
        self.assertEqual([m.id for m in pool.members("")], [
            "gemini-4-hydrogen", "gemini-helium", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3-flash-preview",
            "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"])


class PoolChatTest(unittest.TestCase):
    def setUp(self):
        self.world = World()
        self.pool = self.world.pool()
        self.chat = self.world.chat(self.pool)

    def ask(self, steps=3):
        for _ in range(steps):
            self.chat(QUESTION)

    def test_a_question_stays_on_its_model(self):
        self.chat.claim()
        self.ask()
        self.assertEqual(self.world.asked, ["model-a"] * 3)

    def test_googles_minute_refusal_moves_the_question_to_another_model(self):
        self.chat.claim()
        self.chat(QUESTION)
        self.world.refusals["model-a"] = gemini_chat.RateLimited("x", retry_after=40, kind="minute")
        self.chat(QUESTION)
        self.assertEqual(self.world.asked, ["model-a", "model-b"])
        self.assertEqual(self.pool.room()["model-a"], 0)  # paused for Google's 40 s

    def test_a_refusal_moves_on_at_once_without_waiting(self):
        self.chat.claim()
        self.world.refusals["model-a"] = gemini_chat.RateLimited("x", retry_after=5, kind="minute")
        self.chat(QUESTION)
        self.assertEqual((self.world.asked, self.world.slept), (["model-b"], []))

    def test_with_no_other_model_its_own_short_wait_is_waited_out(self):
        self.pool.quotas["model-b"].spend()
        self.chat.claim()
        self.world.refusals["model-a"] = gemini_chat.RateLimited("x", retry_after=5, kind="minute")
        self.chat(QUESTION)
        self.assertEqual((self.world.asked, self.world.slept), (["model-a"], [5]))

    def test_googles_day_refusal_marks_the_model_used_up(self):
        self.chat.claim()
        self.world.refusals["model-a"] = gemini_chat.RateLimited("x", kind="day")
        self.ask(2)
        self.assertEqual(self.world.asked, ["model-b", "model-b"])
        self.assertTrue(self.pool.quotas["model-a"].day_used())

    def test_with_no_room_anywhere_it_waits_up_to_a_minute_then_is_busy(self):
        held = [self.pool.claim() for _ in range(8)]
        with self.assertRaises(gemini_chat.RateLimited) as caught:
            self.chat(QUESTION)
        self.assertEqual(caught.exception.kind, "minute")
        self.assertEqual(sum(self.world.slept), pool.PoolChat.WAIT)
        self.assertEqual(len(held), 8)

    def test_a_waiting_question_starts_when_another_ends(self):
        held = [self.pool.claim() for _ in range(8)]
        self.world.hook = lambda: self.pool.release(held[0])
        self.chat(QUESTION)
        self.assertEqual((self.world.asked, self.world.slept), (["model-a"], [1.0]))

    def test_every_day_used_is_tomorrow_at_once(self):
        for quota in self.pool.quotas.values():
            quota.spend()
        with self.assertRaises(gemini_chat.RateLimited) as caught:
            self.chat(QUESTION)
        self.assertEqual((caught.exception.kind, self.world.slept), ("day", []))
        self.assertIn("RATE_LIMITED (day)", str(caught.exception.reason))

    def test_a_question_cached_on_another_model_goes_there(self):
        body = {"messages": QUESTION}
        self.pool.cache.put(self.pool.cache.key("models/model-b:generateContent", body), {"cached": True})
        self.chat.claim()  # most room: model-a
        self.chat(QUESTION)
        self.assertEqual(self.world.asked, ["model-b"])

    def test_a_moved_question_sends_no_signature_from_the_first_model(self):
        call = {"functionCall": {"name": "resolve_player", "args": {"name": "b"}, "id": "c1"}, "thoughtSignature": "SIG-A"}
        replies = {"model-a": [{"candidates": [{"content": {"role": "model", "parts": [call]}, "finishReason": "STOP"}]},
                              gemini_chat.RateLimited("x", kind="day")],
                   "model-b": [{"candidates": [{"content": {"role": "model", "parts": [{"text": "Boomie."}]},
                                                "finishReason": "STOP"}]}]}
        sent = []

        def poster(path, body, key, sleep=None):
            sent.append((path, json.dumps(body)))
            got = replies[path.split("/")[1].split(":")[0]].pop(0)
            if isinstance(got, Exception):
                raise got
            return got
        chat = pool.PoolChat(self.pool, make=lambda member, gate: gemini_chat.GeminiChat(
            key="k", poster=poster, cache=self.pool.cache, gate=gate), sleep=self.world.sleep, clock=self.world.clock)
        history = list(QUESTION)
        out = chat(history)
        history += [{"role": "assistant", "content": "", "tool_calls": out["message"]["tool_calls"]},
                    {"role": "tool", "tool_name": "resolve_player", "content": "{}"}]
        self.assertEqual(chat(history)["message"]["content"], "Boomie.")
        path, body = sent[-1]
        self.assertEqual(path, "models/model-b:generateContent")
        self.assertNotIn("SIG-A", body)
        self.assertIn(gemini_chat.SKIP_SIGNATURE, body)


class GuardTest(unittest.TestCase):
    """The strongest models first in line, and a slow or overloaded one costs a question at most one timeout."""

    def setUp(self):
        self.world = World()
        self.pool = self.world.pool((S1, S2, A))
        self.chat = self.world.chat(self.pool)

    def test_the_strongest_with_room_answers(self):
        self.chat.claim()
        self.chat(QUESTION)
        self.assertEqual(self.world.asked, ["strong-1"])

    def test_an_overloaded_strong_model_moves_the_question_past_the_other_strong_ones_at_once(self):
        self.chat.claim()
        self.world.refusals["strong-1"] = OVERLOADED
        self.chat(QUESTION)
        self.assertEqual((self.world.asked, self.world.slept), (["model-a"], []))
        self.assertEqual(self.pool.room()["strong-1"], 0)
        self.chat.claim()  # the next question: strong-1 is skipped, strong-2 tried
        self.chat(QUESTION)
        self.assertEqual(self.world.asked[-1], "strong-2")

    def test_the_skip_doubles_while_it_keeps_failing_and_ends_with_an_answer(self):
        quota = self.pool.quotas["strong-1"]
        quota.unavailable()
        self.assertEqual(quota.paused, pool.COOLDOWN)
        self.world.now = pool.COOLDOWN
        quota.unavailable()
        self.assertEqual(quota.paused, pool.COOLDOWN + 2 * pool.COOLDOWN)
        self.world.now = 3 * pool.COOLDOWN
        self.chat.claim()
        self.chat(QUESTION)  # answered: the next failure is skipped for COOLDOWN again
        self.assertEqual((self.world.asked, quota.failures), (["strong-1"], 0))

    def test_a_slow_answer_is_kept_and_the_rest_of_the_question_moves_on(self):
        chat = pool.PoolChat(self.pool, make=lambda member, gate: SlowChat(gate, self.world, {"strong-1": 7}),
                             sleep=self.world.sleep, clock=self.world.clock)
        chat.claim()
        chat(QUESTION)
        chat(QUESTION)
        self.assertEqual(self.world.asked, ["strong-1", "model-a"])
        self.assertEqual(self.pool.room()["strong-1"], 0)  # later questions skip it for a while

    def test_the_last_models_in_line_keep_the_usual_retries(self):
        self.assertEqual(pool.poster(A).keywords, {"retry_limited": False})
        self.assertEqual(pool.poster(S1).keywords, {"retry_limited": False, "timeout": 12, "retries": 0})  # S1's
        only = self.world.pool((A,))
        chat = self.world.chat(only)
        chat.claim()
        self.world.refusals["model-a"] = OVERLOADED
        with self.assertRaises(urllib.error.URLError):  # nothing after it: the loop says the service failed
            chat(QUESTION)


if __name__ == "__main__":
    unittest.main()

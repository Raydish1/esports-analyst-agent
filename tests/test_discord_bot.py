"""The Discord bot end to end, over HTTP: signed commands in, a fake agent in the real queue, and Discord's side of the
edits played by a mock transport. No model, no network."""

import base64
import contextlib
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from email import message_from_bytes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "app" / "server"))
sys.path.insert(0, str(ROOT / "app" / "dev"))
import httpx  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import discord_admin  # noqa: E402
import discord_bot  # noqa: E402
import events  # noqa: E402
import mcp_server  # noqa: E402
import pool  # noqa: E402
import worker as workers  # noqa: E402

PRIVATE = Ed25519PrivateKey.generate()
PUBLIC_HEX = PRIVATE.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
TOKEN = "interaction-token"
CARD = {"kind": "lifetime", "player": {"name": "megD", "modes": {}}}


def answered(text, **more):
    return {"type": "answer", "text": text, "outcome": "answered", "problem": None, "notes": [], "suggestions": [], **more}


def which(*names):
    """An answer that asks which player each name meant, with two candidates each."""
    return answered("Which one did you mean?", outcome="suggestions", suggestions=[{"name": n, "options": [
        {"label": f"{n.title()}!", "detail": "47 official results, 2022 to 2026", "reply": "the first one"},
        {"label": f"{n}_2", "detail": "", "reply": "the second one"}]} for n in names])


class FakeAgent:
    """Answers with event, once gate is open; a list of events answers in turn. room: what the model pool says to a
    claim."""

    def __init__(self, event=None, cards=(), room=True):
        self.event, self.cards, self.room, self.asked = event or answered("megD won 3."), list(cards), room, []
        self.gate = threading.Event()
        self.gate.set()

    def claim(self):
        return self.room

    def ask(self, question, emit):
        self.asked.append(question)
        self.gate.wait(10)
        return self.event.pop(0) if isinstance(self.event, list) else self.event

    def figures(self):
        return self.cards


class Renderer:
    """fail: how many cards, from the first, can't be drawn."""

    def __init__(self, fail=0):
        self.fail, self.drawn = fail, 0

    async def draw(self, card, mode=None):
        self.drawn += 1
        if self.drawn <= self.fail:
            raise RuntimeError("the browser is gone")
        return base64.b64encode(f"jpeg {self.drawn}".encode()).decode()


def form(request):
    """A multipart edit's parts, by name."""
    whole = message_from_bytes(b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n" + request.content)
    return {p.get_param("name", header="content-disposition"): p.get_payload(decode=True) for p in whole.get_payload()}


class Discord:
    """Discord's API: keeps every request, and answers with the statuses given, then 200s. As Discord does, an edit that
    lists attachments keeps only those of the message's images it lists, and gives a new one its own ID."""

    def __init__(self, *statuses):
        self.statuses, self.requests, self.images = list(statuses), [], {}

    def __call__(self, request):
        self.requests.append(request)
        status = self.statuses.pop(0) if self.statuses else 200
        if status == 200 and request.headers["content-type"].startswith("multipart"):
            parts, images = form(request), {}
            for a in json.loads(parts["payload_json"])["attachments"]:
                new = parts.get(f"files[{a['id']}]")
                images[f"id-{len(self.requests)}" if new else a["id"]] = new or self.images[a["id"]]
            self.images = images
        return httpx.Response(status, json={"attachments": [{"id": i} for i in self.images]})


class BotTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.log = self.folder / "requests.jsonl"
        self.printed = io.StringIO()
        quiet = contextlib.redirect_stdout(self.printed)
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def start(self, agent=None, discord=None, renderer=None, user=20, server=100, max_waiting=20, start=True, **options):
        self.agent, self.discord = agent or FakeAgent(), discord or Discord()
        queue = workers.Worker(lambda: self.agent, workers=2, max_waiting=max_waiting, poll=0.01)
        if start:
            queue.start()
        self.limits = discord_bot.DailyLimits(self.folder / "limits.json", user, server, day=lambda: "2026-12-29")
        app = FastAPI()
        self.bot = discord_bot.Bot(discord_bot.public_key(PUBLIC_HEX), queue, renderer, self.limits, self.log,
                                   httpx.MockTransport(self.discord), poll=0.01, pause=0.01, **options)
        discord_bot.add(app, self.bot)
        client = TestClient(app)
        client.__enter__()  # one event loop for the whole test, so background work goes on between requests
        self.addCleanup(client.__exit__, None, None, None)
        self.client = client

    def post(self, body, signature=None, timestamp="1798500000"):
        raw = json.dumps(body).encode()
        signature = PRIVATE.sign(timestamp.encode() + raw).hex() if signature is None else signature
        return self.client.post("/discord/interactions", content=raw,
                                headers={"X-Signature-Ed25519": signature, "X-Signature-Timestamp": timestamp})

    def command(self, question="how many wins has megd", user="u1", server="s1"):
        body = {"type": 2, "application_id": "app", "token": TOKEN, "member": {"user": {"id": user}},
                "data": {"name": "cortex", "options": [{"name": "question", "type": 3, "value": question}]}}
        if server:
            body["guild_id"] = server
        return self.post(body).json()

    def eventually(self, done):
        end = time.monotonic() + 10
        while not done():
            self.assertLess(time.monotonic(), end, "it never happened")
            time.sleep(0.01)

    def logged(self, n):
        """The log's outcomes once it has n lines, each with its server."""
        def lines():
            return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        self.eventually(lambda: len(lines()) >= n)
        return [(one["server"], one["outcome"]) for one in map(json.loads, lines())]

    def edited(self, n=0):
        self.eventually(lambda: len(self.discord.requests) > n)
        return self.discord.requests[n]

    def content(self):
        return json.loads(self.edited().content)["content"]


class SignatureTest(BotTest):
    def test_ping_gets_pong(self):
        self.start()
        response = self.post({"type": 1})
        self.assertEqual((response.status_code, response.json()), (200, {"type": 1}))

    def test_a_request_discord_didnt_sign_is_refused_and_asks_nothing(self):
        self.start()
        ping = {"type": 1}
        other = Ed25519PrivateKey.generate().sign(b"1798500000" + json.dumps(ping).encode()).hex()
        for signature in (other, "", "not hex", "ab"):
            self.assertEqual(self.post(ping, signature).status_code, 401, signature)
        self.assertEqual(self.client.post("/discord/interactions", json=ping).status_code, 401)
        self.assertEqual(self.agent.asked, [])

    def test_the_signature_covers_the_body_and_the_timestamp(self):
        self.start()
        signature = PRIVATE.sign(b"1798500000" + json.dumps({"type": 1}).encode()).hex()
        self.assertEqual(self.post({"type": 1}, signature).status_code, 200)
        self.assertEqual(self.post({"type": 2}, signature).status_code, 401)
        self.assertEqual(self.post({"type": 1}, signature, timestamp="1798500001").status_code, 401)

    def test_a_missing_or_malformed_key_leaves_the_bot_off(self):
        self.assertIsNone(discord_bot.settings({}))
        self.assertIsNone(discord_bot.settings({"DISCORD_PUBLIC_KEY": "nonsense"}))
        self.assertIsNone(discord_bot.settings({"DISCORD_PUBLIC_KEY": "abcd"}))


class AnswerTest(BotTest):
    def test_the_reply_is_deferred_while_the_agent_works_then_edited(self):
        agent = FakeAgent()
        agent.gate.clear()
        self.start(agent)
        self.assertEqual(self.command("  how many\nwins has megd "), {"type": 5})
        self.eventually(lambda: agent.asked)
        self.assertEqual((agent.asked, self.discord.requests), (["how many wins has megd"], []))
        agent.gate.set()
        request = self.edited()
        self.assertEqual((request.method, str(request.url)),
                         ("PATCH", f"https://discord.com/api/v10/webhooks/app/{TOKEN}/messages/@original"))
        self.assertEqual(json.loads(request.content),
                         {"content": "> how many wins has megd\nmegD won 3.", "allowed_mentions": {"parse": []}})
        self.assertEqual(self.logged(1), [("s1", "answered")])
        self.assertNotIn(TOKEN, self.printed.getvalue() + self.log.read_text(encoding="utf-8"))

    def test_the_reply_doesnt_wait_for_a_conversation_to_open(self):
        opening = threading.Event()
        self.start()
        make = self.bot.worker.make_agent
        self.bot.worker.make_agent = lambda: opening.wait(10) and make()
        self.assertEqual(self.command(), {"type": 5})
        self.assertEqual(self.discord.requests, [])
        opening.set()
        self.assertIn("megD won 3.", self.content())

    def test_each_card_is_added_as_its_drawn_and_the_ones_before_stay(self):
        self.start(FakeAgent(cards=[CARD, CARD, CARD]), renderer=Renderer())
        self.command()
        self.assertIn("megD won 3.", self.content())
        self.edited(3)
        self.eventually(lambda: len(self.discord.images) == 3)
        self.assertEqual(list(self.discord.images.values()), [b"jpeg 1", b"jpeg 2", b"jpeg 3"])
        self.assertEqual(form(self.edited(1))["files[0]"], b"jpeg 1")  # alone, before the second is drawn

    def test_a_card_that_cant_be_drawn_doesnt_cost_the_next_one(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.start(FakeAgent(cards=[CARD, CARD]), renderer=Renderer(fail=1))
            self.command()
            self.eventually(lambda: list(self.discord.images.values()) == [b"jpeg 2"])

    def test_a_card_that_cant_be_drawn_leaves_the_answer(self):
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            self.start(FakeAgent(cards=[CARD]), renderer=Renderer(fail=1))
            self.command()
            self.assertIn("megD won 3.", self.content())
            self.eventually(lambda: "the browser is gone" in errors.getvalue())
        self.assertEqual(len(self.discord.requests), 1)

    def test_an_edit_discord_doesnt_take_yet_is_tried_again(self):
        self.start(discord=Discord(404, 503))
        self.command()
        self.assertEqual(self.logged(1), [("s1", "answered")])
        self.assertEqual(len(self.discord.requests), 3)

    def test_an_edit_discord_refuses_is_logged_without_its_token(self):
        self.start(discord=Discord(400))
        self.command()
        self.assertEqual(self.logged(1), [("s1", "not delivered")])
        self.assertEqual(len(self.discord.requests), 1)
        self.assertNotIn(TOKEN, self.printed.getvalue())

    def test_an_answer_that_never_comes_ends_before_the_token_does(self):
        agent = FakeAgent()
        agent.gate.clear()
        self.addCleanup(agent.gate.set)
        self.start(agent, expires=0.05)
        self.command()
        self.assertIn(discord_bot.LATE, self.content())
        self.assertEqual(self.logged(1), [("s1", "too late")])

    def test_only_its_own_command_with_a_question_in_a_server(self):
        self.start()
        other = self.post({"type": 2, "guild_id": "s1", "data": {"name": "other"}}).json()
        for reply in (other, self.command("   "), self.command("x" * 501), self.command(server=None)):
            self.assertEqual((reply["type"], reply["data"]["flags"]), (4, 64))
        self.assertEqual(self.agent.asked, [])


class PickTest(BotTest):
    """The answer asks which player a name meant: its asker picks with a button, or a dropdown for each name."""

    def ask(self, *events_, **options):
        """Asks, and returns the components under the clarifying answer."""
        self.start(FakeAgent(list(events_)), **options)
        self.command("wins for dragon")
        return self.sent(0)["components"]

    def sent(self, n):
        return json.loads(self.edited(n).content)

    def click(self, component, value=None, user="u1"):
        data = {"custom_id": component["custom_id"], **({"values": [value]} if value else {})}
        return self.post({"type": 3, "application_id": "app", "token": "pick-token", "guild_id": "s1", "data": data,
                          "member": {"user": {"id": user}}}).json()

    def test_a_button_answers_the_question_in_the_same_message(self):
        (row,) = self.ask(which("dragon"), answered("Dragon! won 3."), user=1)
        self.assertEqual([b["label"] for b in row["components"]], ["1. Dragon!", "2. dragon_2"])
        self.assertTrue(self.content().endswith(discord_bot.PICK))
        self.assertEqual(self.click(row["components"][1]), {"type": 6})
        self.assertEqual(self.sent(1), {"content": "> wins for dragon\n> dragon: **dragon\\_2**\n" + discord_bot.LOOKING,
                                        "components": [], "allowed_mentions": {"parse": []}})
        self.assertEqual(self.sent(2)["content"], "> wins for dragon\n> dragon: **dragon\\_2**\nDragon! won 3.")
        self.assertIn("/pick-token/", str(self.edited(2).url))  # the pick's own 15 minutes
        self.assertEqual(self.agent.asked, ["wins for dragon", "the second one"])
        self.assertEqual(self.logged(2), [("s1", "suggestions"), ("s1", "answered after a pick")])
        self.assertEqual(self.limits.used["user"]["u1"], 1)  # its limit is 1: the pick wasn't counted

    def test_only_the_asker_can_pick_and_only_once(self):
        (row,) = self.ask(which("dragon"), answered("Dragon! won 3."))
        first = row["components"][0]
        other = self.click(first, user="u2")
        self.assertEqual((other["type"], other["data"]), (4, {"content": discord_bot.NOT_YOURS, "flags": 64}))
        self.assertEqual(self.click(first), {"type": 6})
        self.assertEqual(self.click(first)["data"]["content"], discord_bot.GONE)
        self.logged(2)
        self.assertEqual(len(self.agent.asked), 2)

    def test_several_names_get_a_dropdown_each_and_the_last_pick_asks(self):
        rows = self.ask(which("dragon", "godly"), answered("2-1."))
        dragon, godly = (r["components"][0] for r in rows)
        self.assertEqual([o.get("description") for o in dragon["options"]], ["47 official results, 2022 to 2026", None])
        self.assertEqual(self.click(godly, "0"), {"type": 6})
        self.assertEqual(self.click(godly, "1"), {"type": 6})  # changed before the other is picked
        self.assertEqual(len(self.agent.asked), 1)
        self.click(dragon, "0")
        self.logged(2)
        self.assertEqual(self.agent.asked[1], "the first one for dragon, the second one for godly")

    def test_an_answer_to_a_pick_can_ask_about_another_name(self):
        (row,) = self.ask(which("dragon"), which("godly"), answered("2-1."))
        self.click(row["components"][0])
        (row,) = self.sent(2)["components"]
        self.click(row["components"][0])
        self.assertEqual(self.sent(4)["content"], "> wins for dragon\n> dragon: **Dragon!**\n> godly: **Godly!**\n2-1.")

    def test_a_pick_no_model_has_room_for_can_be_made_again(self):
        (row,) = self.ask(which("dragon"), answered("Dragon! won 3."))
        self.agent.room = pool.Full("day")
        self.click(row["components"][0])
        self.assertIn(events.TOMORROW, self.sent(2)["content"])
        self.assertEqual(self.sent(2)["components"], [row])
        self.assertEqual(self.limits.used["user"]["u1"], 1)  # nothing to give back
        self.agent.room = True
        self.click(row["components"][0])
        self.assertIn("Dragon! won 3.", self.sent(4)["content"])

    def test_a_pick_made_before_the_last_job_ended_can_be_made_again(self):
        (row,) = self.ask(which("dragon"), answered("Dragon! won 3."))
        (session,) = self.bot.worker.sessions.values()
        self.eventually(lambda: not session.busy)
        session.busy = True
        self.click(row["components"][0])
        self.assertEqual(self.sent(2)["components"], [row])

    def test_a_pick_after_its_conversation_closed_says_so(self):
        (row,) = self.ask(which("dragon"))
        self.bot.worker.sessions.clear()
        self.assertEqual(self.click(row["components"][0])["data"]["content"], discord_bot.GONE)

    def test_a_long_answer_keeps_the_line_about_picking(self):
        text = discord_bot.message("q", {**which("dragon"), "text": "a player " * 400})
        self.assertLess(len(text), 2000)
        self.assertTrue(text.endswith(discord_bot.PICK))


class LimitTest(BotTest):
    def test_each_user_has_a_day_limit(self):
        self.start(user=2)
        replies = [self.command()["type"] for _ in range(2)]
        over = self.command()
        self.assertEqual((replies, over["type"], over["data"]["flags"]), ([5, 5], 4, 64))
        self.assertIn("2 questions for today", over["data"]["content"])
        self.assertEqual(self.command(server="s2")["type"], 4)  # the same user in another server
        self.assertEqual(self.command(user="u2")["type"], 5)
        self.assertIn(("s1", "user limit"), self.logged(5))

    def test_each_server_has_a_day_limit(self):
        self.start(server=2)
        replies = [self.command(user=u)["type"] for u in ("u1", "u2", "u3")]
        self.assertEqual(replies, [5, 5, 4])
        self.assertEqual(self.command(user="u3", server="s2")["type"], 5)
        self.assertIn(("s1", "server limit"), self.logged(4))

    def test_a_question_refused_by_a_server_limit_doesnt_count_for_the_user(self):
        limits = discord_bot.DailyLimits(user=1, server=1)
        self.assertEqual([limits.take("a", "s"), limits.take("b", "s"), limits.take("b", "t")], [None, "server", None])

    def test_a_full_queue_says_so_and_doesnt_count(self):
        self.start(user=2, max_waiting=1, start=False)
        self.command()
        self.eventually(lambda: self.bot.worker.waiting)
        self.command()
        self.assertIn("queue is full", self.content())
        self.assertEqual(self.logged(1), [("s1", "queue full")])
        self.assertEqual(self.limits.used["user"]["u1"], 1)

    def test_a_day_with_no_free_answers_left_says_come_back_tomorrow_and_doesnt_count(self):
        self.start(FakeAgent(room=pool.Full("day")))
        self.command()
        self.assertIn(events.TOMORROW, self.content())
        self.assertEqual(self.logged(1), [("s1", "day used up")])
        self.assertEqual((self.agent.asked, self.limits.used["user"]["u1"]), ([], 0))

    def test_a_restart_keeps_the_days_counts_and_a_new_day_forgets_them(self):
        path, day = self.folder / "limits.json", ["2026-12-29"]

        def limits():
            return discord_bot.DailyLimits(path, user=1, server=9, day=lambda: day[0])
        self.assertIsNone(limits().take("a", "s"))
        again = limits()
        self.assertEqual(again.take("a", "s"), "user")
        day[0] = "2026-12-30"
        self.assertIsNone(again.take("a", "s"))
        path.write_text("{", encoding="utf-8")  # a broken file starts the day over
        self.assertIsNone(limits().take("a", "s"))


class MessageTest(unittest.TestCase):
    def test_a_long_answer_is_cut_under_discords_limit_and_keeps_its_notes(self):
        note = "Couldn't confirm: the answer names X."
        text = discord_bot.message("q" * 500, answered("**1.** a win\n" * 400, notes=[note]))
        self.assertLess(len(text), 2000)
        self.assertIn(note, text)
        self.assertTrue(text.endswith(discord_bot.CUT))
        self.assertTrue(text.removesuffix(discord_bot.CUT).endswith("a win"))

    def test_a_long_answer_without_a_space_is_cut_too(self):
        self.assertLess(len(discord_bot.message("[" * 500, answered("x" * 5000))), 2000)

    def test_a_table_becomes_a_list_and_names_keep_their_underscores(self):
        table = "Sets:\n| Player | Won |\n|---|---:|\n| V3M_T4NQUIL0 | 3 |\n| megD | 1 |\nDone."
        self.assertEqual(discord_bot.discord_markdown(table),
                         "Sets:\nPlayer · Won\n- V3M\\_T4NQUIL0 · 3\n- megD · 1\nDone.")
        self.assertEqual(discord_bot.discord_markdown("`a_b` a_b"), "`a_b` a\\_b")

    def test_a_question_cant_make_the_bot_post_a_link(self):
        self.assertTrue(discord_bot.message("[free](https://x.example)", answered("No.")).startswith(
            "> \\[free\\]\\(https\\:\\/\\/x.example\\)\n"))

    def test_names_without_buttons_say_how_to_pick_one_and_errors_are_the_pages(self):
        self.assertTrue(discord_bot.message("q", which(*"abcdef")).endswith(discord_bot.RETYPE))
        self.assertIn(events.BUSY, discord_bot.message("q", events.unplaced("minute")))
        self.assertIn(events.DOWN, discord_bot.message("q", answered(None, problem=events.DOWN)))


class WarmTest(unittest.IsolatedAsyncioTestCase):
    """The card browser starts with the server (mcp_server.Renderer.warm), whose page isn't up yet at first."""

    def renderer(self, failures):
        renderer = mcp_server.Renderer("http://127.0.0.1:1")
        self.starts = 0

        async def start():
            self.starts += 1
            if self.starts <= failures:
                raise OSError("connection refused")
            renderer.page = object()
        renderer.start = start
        return renderer

    async def test_it_waits_for_the_server_then_starts_once(self):
        renderer = self.renderer(failures=2)
        await renderer.warm(pause=0)
        await renderer.warm(pause=0)
        self.assertEqual(self.starts, 3)

    async def test_it_gives_up_quietly(self):
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            await self.renderer(failures=99).warm(tries=3, pause=0)
        self.assertEqual(self.starts, 3)
        self.assertIn("didn't start", printed.getvalue())


class AdminTest(unittest.TestCase):
    def test_register_sends_the_command_with_the_bot_token_and_prints_the_link(self):
        discord, out = Discord(201), io.StringIO()
        with contextlib.redirect_stdout(out):
            discord_admin.register("42", "bot-token", httpx.MockTransport(discord))
        (request,) = discord.requests
        self.assertEqual((request.method, str(request.url), request.headers["authorization"]),
                         ("POST", "https://discord.com/api/v10/applications/42/commands", "Bot bot-token"))
        sent = json.loads(request.content)
        self.assertEqual((sent["name"], [(o["name"], o["required"]) for o in sent["options"]]),
                         ("cortex", [("question", True)]))
        for described in (sent, *sent["options"]):
            self.assertLessEqual(len(described["description"]), 100)
        self.assertIn("client_id=42&permissions=0&scope=bot+applications.commands", out.getvalue())
        self.assertNotIn("bot-token", out.getvalue())

    def test_usage_counts_each_servers_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "log.jsonl"
            self.assertEqual(discord_admin.usage(path), "No commands yet.")
            lines = [("s1", "busy"), ("s2", "answered"), ("s2", "answered")]
            path.write_text("".join(json.dumps({"at": "2026-12-29T10:00:00+00:00", "server": s, "outcome": o}) + "\n"
                                    for s, o in lines), encoding="utf-8")
            self.assertEqual(discord_admin.usage(path).splitlines(),
                             ["s2: 2 commands, 2026-12-29 to 2026-12-29 (answered 2)",
                              "s1: 1 commands, 2026-12-29 to 2026-12-29 (busy 1)"])


if __name__ == "__main__":
    unittest.main()

import json
import os
import sys
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "app" / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
import react  # noqa: E402
import replay  # noqa: E402
import events  # noqa: E402
import runner  # noqa: E402
import worker as workers  # noqa: E402
from test_agent import Fixture, Scripted, reply  # noqa: E402  the tiny database and a scripted model

QUESTION = "How many results has megd?"


def read(client, job_id, last=None):
    """A job's events from its stream, until the stream ends."""
    headers = {"Last-Event-ID": str(last)} if last is not None else {}
    found = []
    with client.stream("GET", f"/api/jobs/{job_id}/events", headers=headers) as response:
        for line in response.iter_lines():
            if line.startswith("data: "):
                found.append(json.loads(line[6:]))
    return found


class AppTest(Fixture):
    """The server in replay mode, end to end: a recording made on the tiny database, replayed through the real loop."""

    def setUp(self):
        super().setUp()
        self.tools = runner.ProgressTools(self.path)
        ask = Scripted(reply(calls=[("resolve_player", {"name": "megd"})], thinking="Find megd first."),
                       reply(calls=[("run_sql", {"query": "SELECT COUNT(*) AS n FROM v_results WHERE player_id = 7"})]),
                       reply("megD has 2 official results."))
        recorded = json.loads(json.dumps(react.run(QUESTION, self.tools, ask=ask, log=lambda *_: None)))
        index = replay.Index([replay.Recording("run-a", "20261020", 0, [recorded])])
        source = runner.Replay(index, speed=0)
        self.client = TestClient(main.create_app(source, self.tools, examples=[QUESTION, "never recorded"],
                                                 static=Path(self.tmp.name) / "none"))

    def ask(self, question, conversation=None):
        conversation = conversation or self.client.post("/api/conversations").json()["conversation_id"]
        response = self.client.post(f"/api/conversations/{conversation}/questions", json={"question": question})
        self.assertEqual(response.status_code, 200, response.text)
        return conversation, response.json()["job_id"]

    def test_public_mode_limits_each_visitor(self):
        source = runner.Replay(replay.Index([]), speed=0)
        with patch.object(main.Limiter.__init__, "__defaults__", (2, 3600, None)):  # 2 questions an hour
            client = TestClient(main.create_app(source, self.tools, examples=[], static=Path(self.tmp.name) / "none",
                                                public=True))
            conversation = client.post("/api/conversations").json()["conversation_id"]
            codes = [client.post(f"/api/conversations/{conversation}/questions", json={"question": f"q{i}"},
                                 headers={"CF-Connecting-IP": "1.2.3.4"}).status_code for i in range(3)]
            other = client.post(f"/api/conversations/{conversation}/questions", json={"question": "q"},
                                headers={"CF-Connecting-IP": "5.6.7.8"}).status_code
        self.assertEqual(codes[2], 429)
        self.assertNotEqual(other, 429)

    def test_a_question_the_queue_turns_away_doesnt_count_against_the_visitor(self):
        class Quiet:
            def ask(self, question, emit):
                return {"type": "answer", "text": "ok"}
        queue = workers.Worker(lambda **o: Quiet(), max_waiting=1)
        source = runner.Replay(replay.Index([]), speed=0)
        with patch.object(main.Limiter.__init__, "__defaults__", (2, 3600, None)):  # 2 questions an hour
            client = TestClient(main.create_app(source, self.tools, worker=queue, examples=[],
                                                static=Path(self.tmp.name) / "none", public=True))

            def ask():
                conversation = client.post("/api/conversations").json()["conversation_id"]
                return client.post(f"/api/conversations/{conversation}/questions", json={"question": "q"},
                                   headers={"Fly-Client-IP": "1.2.3.4"}).status_code
            codes = [ask(), ask()]  # the second finds the queue full
            queue.run_next()
            codes.append(ask())
        self.assertEqual(codes, [200, 503, 200])

    def test_the_limiter_forgets_after_its_window(self):
        now = [0.0]
        limiter = main.Limiter(most=1, window=60, clock=lambda: now[0])
        self.assertEqual((limiter.allow("a"), limiter.allow("a"), limiter.allow("b")), (True, False, True))
        now[0] = 61
        self.assertTrue(limiter.allow("a"))

    def test_info_offers_only_recorded_examples(self):
        self.assertEqual(self.client.get("/api/info").json(), {"mode": "replay", "examples": [QUESTION], "models": []})

    def test_polling_gives_the_same_events_as_the_stream(self):
        _, job = self.ask(QUESTION)
        polled, after = [], 0
        for _ in range(50):
            out = self.client.get(f"/api/jobs/{job}/poll", params={"after": after}).json()
            polled += out["events"]
            after = out["next"]
            if out["finished"]:
                break
        self.assertEqual(polled, read(self.client, job))
        self.assertEqual(polled[-1]["type"], "done")
        self.assertEqual(self.client.get("/api/jobs/nope/poll").status_code, 404)

    def test_a_question_streams_its_progress_then_the_answer(self):
        _, job = self.ask(QUESTION)
        found = read(self.client, job)
        kinds = [e["type"] for e in found]
        self.assertEqual(kinds[0], "queued")
        self.assertEqual(kinds[-1], "done")
        self.assertEqual([e for e in kinds if e in ("thinking", "tool_started", "step")],
                         ["thinking", "tool_started", "step", "thinking", "tool_started", "step", "thinking", "step"])
        labels = [e["label"] for e in found if e["type"] == "tool_started"]
        self.assertEqual(labels, ["Figuring out who “megd” is", "Querying the database"])
        answer = next(e for e in found if e["type"] == "answer")
        self.assertEqual(answer["text"], "megD has 2 official results.")
        self.assertEqual(answer["replay"], {"source": "run-a", "seed": 0})
        query = [e for e in found if e["type"] == "step"][1]["calls"][0]
        self.assertEqual(query["result"]["tables"][0]["rows"], [[2]])

    def test_a_reconnecting_page_gets_only_what_it_missed(self):
        _, job = self.ask(QUESTION)
        everything = read(self.client, job)
        self.assertEqual(read(self.client, job, last=len(everything) - 3), everything[-2:])

    def test_a_question_with_no_recording(self):
        _, job = self.ask("never recorded")
        found = read(self.client, job)
        self.assertEqual([e["type"] for e in found][-2:], ["error", "done"])
        self.assertIn("no recording", found[-2]["message"])

    def test_a_follow_up_without_a_recording_is_refused_and_the_conversation_goes_on(self):
        conversation, job = self.ask(QUESTION)
        read(self.client, job)
        _, job = self.ask("now only 2v2", conversation)
        self.assertIn("follow-up", read(self.client, job)[-2]["message"])

    def test_the_page_is_always_revalidated(self):
        self.assertEqual(self.client.get("/missing.js").headers.get("cache-control"), "no-cache")
        self.assertNotEqual(self.client.get("/api/info").headers.get("cache-control"), "no-cache")

    def test_bad_requests(self):
        self.assertEqual(self.client.post("/api/conversations/nope/questions", json={"question": "q"}).status_code, 404)
        conversation = self.client.post("/api/conversations").json()["conversation_id"]
        url = f"/api/conversations/{conversation}/questions"
        self.assertEqual(self.client.post(url, json={"question": ""}).status_code, 422)
        self.assertEqual(self.client.post(url, json={"question": "x" * 501}).status_code, 422)
        self.assertEqual(self.client.post(url, json={"question": "   "}).status_code, 422)
        self.assertEqual(self.client.get("/api/jobs/nope/events").status_code, 404)


class StubCards:
    def lifetime(self, player_id):
        return {"player_id": player_id, "name": "A", "crew": False} if player_id == 1 else None

    def scope(self, players):
        return "scope"

    def head_to_head(self, player_id, opponent_id):
        return [{"kind": "head_to_head"}, {"kind": "sets"}] if (player_id, opponent_id) == (1, 2) else []


class PreviewTest(Fixture):
    """The card previews for app/dev/compare_card.py: served only with preview on."""

    def client(self, preview):
        source = runner.Replay(replay.Index([]), speed=0)
        return TestClient(main.create_app(source, runner.ProgressTools(self.path), static=Path(self.tmp.name) / "none",
                                          preview=preview, cards=StubCards()))

    def test_off_by_default(self):
        self.assertEqual(self.client(False).get("/api/preview/lifetime/1").status_code, 404)

    def test_each_preview(self):
        client = self.client(True)
        self.assertEqual(client.get("/api/preview/lifetime/1").json()["kind"], "lifetime")
        self.assertEqual(client.get("/api/preview/lifetime/9").status_code, 404)
        self.assertEqual(client.get("/api/preview/head_to_head/1/2").json(), {"kind": "head_to_head"})
        self.assertEqual(client.get("/api/preview/sets/1/2").json(), {"kind": "sets"})
        self.assertEqual(client.get("/api/preview/sets/1/3").status_code, 404)


class EarningsSettingTest(unittest.TestCase):
    def test_on_by_default_the_flag_wins_over_the_environment(self):
        self.assertTrue(main.card_earnings(None, None))
        self.assertFalse(main.card_earnings(None, "off"))
        self.assertTrue(main.card_earnings("on", "off"))
        self.assertFalse(main.card_earnings("off", None))
        with self.assertRaises(SystemExit):
            main.card_earnings(None, "maybe")


HEADER = {"run": "20261117T000000Z", "title": "Web app session", "model": "m", "variant": "v", "think": True,
          "seeds": [0], "max_steps": 8, "ollama": "x", "snapshot": {"file": "f", "build_id": "b"}}


class LiveTest(Fixture):
    """Live mode with a scripted model in place of the model server: the same events, and a transcript per conversation."""

    def setUp(self):
        super().setUp()
        self.folder = Path(self.tmp.name) / "web"
        self.tools = runner.ProgressTools(self.path)

    def client(self, chat):
        source = runner.Live(None, HEADER, self.folder, chat=chat)
        return TestClient(main.create_app(source, self.tools, examples=["any question"], static=self.folder / "none"))

    def ask(self, client, question):
        conversation = client.post("/api/conversations").json()["conversation_id"]
        job = client.post(f"/api/conversations/{conversation}/questions", json={"question": question}).json()["job_id"]
        return read(client, job)

    def test_live_mode_streams_and_saves_the_transcript(self):
        chat = Scripted(reply(calls=[("resolve_player", {"name": "megd"})]), reply("megD has 2 official results."))
        client = self.client(chat)
        self.assertEqual(client.get("/api/info").json(), {"mode": "live", "examples": ["any question"],
                                                          "models": [{"id": "qwen", "label": runner.react.MODEL}]})
        found = self.ask(client, QUESTION)
        answer = next(e for e in found if e["type"] == "answer")
        self.assertEqual((answer["text"], "replay" in answer), ("megD has 2 official results.", False))
        (transcript,) = self.folder.glob("*.jsonl")
        self.assertEqual(json.loads(transcript.read_text(encoding="utf-8"))["question"], QUESTION)
        self.assertTrue(transcript.with_suffix(".md").exists())

    def test_the_cards_line_goes_to_the_history_and_the_transcript(self):
        chat = Scripted(reply(calls=[("resolve_player", {"name": "megd"})]), reply("megD has 2 official results."))
        agent = runner.Agent(self.tools, runner.Live(None, HEADER, self.folder, chat=chat))
        agent.ask(QUESTION, lambda event: None)
        card = {"kind": "lifetime", "player": {"name": "megD", "modes": {"1v1": {"results": 2, "first": 0, "second": 1,
                                                                                 "third": 0, "top8": 2}}}}
        agent.shown([card])
        said = "megD in 1v1 only 2 results, GOLD 0, SILVER 1, BRONZE 0, TOP 8 2"
        self.assertIn(said, agent.conversation.current[-1]["content"])
        (transcript,) = self.folder.glob("*.jsonl")
        self.assertIn(said, json.loads(transcript.read_text(encoding="utf-8"))["shown"])

    def test_two_questions_at_once_each_hear_only_their_own_tool_calls(self):
        both = threading.Barrier(2, timeout=10)

        def chat_for(name):
            script = Scripted(reply(calls=[("resolve_player", {"name": name})]), reply("Done."))

            def chat(messages, **model):
                if not script.sent:
                    both.wait()  # both questions are under way before either calls a tool
                return script(messages, **model)
            return chat
        made = iter([chat_for("megd"), chat_for("raydish")])
        backends = {"qwen": runner.Backend("qwen", lambda: next(made), {"model": "q", "think": True, "seed": 0})}
        source = runner.Live(None, HEADER, self.folder, backends=backends)
        queue = workers.Worker(lambda **o: runner.Agent(self.tools, source, **o), workers=2).start()
        jobs = [queue.submit(queue.open().id, f"how many results has {name}?") for name in ("megd", "raydish")]
        for job in jobs:
            while not job.wait(len(job.events), 10)[1]:
                pass
        heard = [[e["label"] for e in job.events if e["type"] == "tool_started"] for job in jobs]
        self.assertEqual(heard, [[events.tool_label("resolve_player", {"name": n}, {})] for n in ("megd", "raydish")])

    def test_a_conversation_keeps_the_model_it_was_opened_with(self):
        qwen = Scripted(reply("from qwen"))
        made = []

        def sonnet():  # a chat per conversation, as the Anthropic backend needs
            made.append(Scripted(reply("from sonnet")))
            return made[-1]

        backends = {"qwen": runner.Backend("qwen", lambda: qwen, {"model": "q", "think": True, "seed": 0}),
                    "sonnet": runner.Backend("sonnet", sonnet, {"model": "s", "think": True, "seed": 0})}
        source = runner.Live(None, HEADER, self.folder, backends=backends)
        client = TestClient(main.create_app(source, self.tools, examples=["any question"], static=self.folder / "none"))
        self.assertEqual([m["id"] for m in client.get("/api/info").json()["models"]], ["qwen", "sonnet"])

        def answer(body):
            conversation = client.post("/api/conversations", json=body).json()["conversation_id"]
            job = client.post(f"/api/conversations/{conversation}/questions", json={"question": "hi there"}).json()
            return next(e for e in read(client, job["job_id"]) if e["type"] == "answer")

        self.assertEqual(answer({"model": "sonnet"})["text"], "from sonnet")
        self.assertEqual(answer({})["text"], "from qwen")  # the first is the default
        self.assertEqual(len(made), 1)
        self.assertEqual(client.post("/api/conversations", json={"model": "gpt"}).status_code, 422)
        headers = [json.loads(p.read_text(encoding="utf-8")) for p in self.folder.glob("*.jsonl")]
        self.assertTrue(headers)

    def test_a_grayed_out_model_is_shown_but_cant_be_opened(self):
        backends = {"gemini": runner.Backend("gemini", lambda: Scripted(reply("from gemini")),
                                             {"model": "g", "think": True, "seed": 0}),
                    "qwen": runner.Backend("qwen", lambda: None, {"model": "q"}, disabled="Not available on the public site")}
        source = runner.Live(None, HEADER, self.folder, backends=backends)
        client = TestClient(main.create_app(source, self.tools, examples=["any question"], static=self.folder / "none"))
        self.assertEqual(client.get("/api/info").json()["models"],
                         [{"id": "gemini", "label": "gemini"},
                          {"id": "qwen", "label": "qwen", "disabled": "Not available on the public site"}])
        self.assertEqual(client.post("/api/conversations", json={"model": "qwen"}).status_code, 403)
        self.assertEqual(client.post("/api/conversations", json={"model": "gemini"}).status_code, 200)
        self.assertEqual(source.state("qwen").model["model"], "g")  # never the grayed-out one

    def test_the_model_server_address_never_reaches_the_page(self):
        def down(messages, **model):
            raise urllib.error.URLError("http://10.1.2.3:11434 refused the connection")

        with patch.dict(os.environ, {"OLLAMA_BASE_URL": "http://10.1.2.3:11434"}):
            found = self.ask(self.client(down), QUESTION)
        answer = next(e for e in found if e["type"] == "answer")
        self.assertEqual(answer["problem"], events.DOWN)
        self.assertNotIn("10.1.2.3", json.dumps(found))



class BackendsTest(unittest.TestCase):
    """The models a live page offers (main.live_backends)."""
    KEYS = {"GEMINI_API_KEY": "g", "ANTHROPIC_API_KEY": "a", "OLLAMA_BASE_URL": "http://gpu", "LLM_PROVIDER": ""}

    def listed(self, public, up, **env):
        with patch.dict(os.environ, {**self.KEYS, **env}):
            return {k: b.disabled for k, b in main.live_backends(public, up).items()}

    def test_a_public_site_lets_visitors_pick_only_gemini(self):
        found = self.listed(True, True)
        self.assertEqual(list(found), ["gemini", "qwen", "sonnet"])
        self.assertEqual(found["gemini"], None)
        self.assertTrue(found["qwen"] and found["sonnet"])

    def test_at_home_qwen_is_grayed_out_only_while_the_gpu_is_off(self):
        self.assertEqual(self.listed(False, True), {"gemini": None, "qwen": None, "sonnet": None})
        self.assertEqual(self.listed(False, False)["qwen"], "The GPU server is off right now")

    def test_a_public_site_lists_the_others_even_without_their_keys(self):
        found = self.listed(True, False, ANTHROPIC_API_KEY="", OLLAMA_BASE_URL="")
        self.assertEqual(list(found), ["gemini", "qwen", "sonnet"])
        self.assertEqual(found["gemini"], None)

    def test_llm_provider_picks_the_default_and_a_missing_key_isnt_listed(self):
        self.assertEqual(list(self.listed(False, True, LLM_PROVIDER="ollama")), ["qwen", "gemini", "sonnet"])
        self.assertNotIn("sonnet", self.listed(False, True, ANTHROPIC_API_KEY=""))


class VisitorTest(unittest.TestCase):
    def test_the_proxys_reported_address(self):
        def request(headers):
            return type("R", (), {"headers": headers, "client": type("C", (), {"host": "proxy"})()})()
        self.assertEqual(main.visitor(request({"fly-client-ip": "1.2.3.4"})), "1.2.3.4")
        self.assertEqual(main.visitor(request({"cf-connecting-ip": "5.6.7.8"})), "5.6.7.8")
        self.assertEqual(main.visitor(request({})), "proxy")


if __name__ == "__main__":
    unittest.main()

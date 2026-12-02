import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "app" / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
import react  # noqa: E402
import replay  # noqa: E402
import runner  # noqa: E402
import streaming  # noqa: E402
import worker as workers  # noqa: E402
from test_agent import Fixture, Scripted, reply  # noqa: E402

QUESTION = "How many results has megd?"
CALL = {"function": {"name": "resolve_player", "arguments": {"name": "megd"}}}
LAST = {"model": "qwen3:30b", "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop",
        "prompt_eval_count": 9516, "eval_count": 41}


def piece(thinking="", content="", calls=None):
    """One chunk of a stream, as Ollama sends it while the model writes."""
    message = {"role": "assistant", "content": content, **({"thinking": thinking} if thinking else {})}
    if calls:
        message["tool_calls"] = calls
    return {"model": "qwen3:30b", "message": message, "done": False}


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class AssembledTest(unittest.TestCase):
    def test_a_streamed_step_comes_back_as_the_reply_react_chat_returns(self):
        got = streaming.assembled([piece("Find megd "), piece("first."), piece(calls=[CALL]), LAST])
        self.assertEqual(got, {"model": "qwen3:30b", "done": True, "done_reason": "stop", "prompt_eval_count": 9516,
                               "eval_count": 41, "message": {"role": "assistant", "content": "",
                                                             "thinking": "Find megd first.", "tool_calls": [CALL]}})

    def test_an_answer_keeps_its_text_and_has_no_tool_calls(self):
        got = streaming.assembled([piece("Done."), piece(content="megD has "), piece(content="2."), LAST])
        self.assertEqual(got["message"], {"role": "assistant", "content": "megD has 2.", "thinking": "Done."})

    def test_the_thinking_reaches_the_page_in_pieces_that_add_up_to_it(self):
        sent = []
        got = streaming.assembled([piece(f"word{i} ") for i in range(30)] + [LAST], sent.append, Clock())
        self.assertEqual("".join(sent), got["message"]["thinking"])
        self.assertGreater(len(sent), 1)
        self.assertTrue(all(len(s) >= streaming.FLUSH_CHARS for s in sent[:-1]))  # time stood still: by size only

    def test_a_short_piece_goes_after_a_pause(self):
        sent, clock = [], Clock()

        def chunks():
            yield piece("short")
            clock.now += 1
            yield piece(" then more")
            yield LAST
        streaming.assembled(chunks(), sent.append, clock)
        self.assertEqual(sent, ["short then more"])

    def test_a_stream_cut_off_or_refused_fails_so_the_runner_asks_again(self):
        with self.assertRaises(streaming.Incomplete):
            streaming.assembled([piece("Find megd")])
        with self.assertRaises(ValueError):
            streaming.assembled([{"error": "model not found"}])


class ChatTest(unittest.TestCase):
    """streaming.chat against a stand-in for the model server."""

    def test_the_request_is_react_chats_with_streaming_on(self):
        received = []

        class Server(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                for line in (piece("Find megd first."), piece(calls=[CALL]), LAST):
                    self.wfile.write(json.dumps(line).encode() + b"\n")

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        messages, model, sent, unstreamed = [{"role": "user", "content": QUESTION}], {"model": "m", "think": True, "seed": 3}, [], []
        with patch.dict(os.environ, {"OLLAMA_BASE_URL": f"http://127.0.0.1:{server.server_port}/"}):
            got = streaming.chat(messages, sent.append, tools=react.TOOLS, **model)
        with patch.object(react, "ollama", lambda path, payload, timeout: unstreamed.append((path, payload))):
            react.chat(messages, tools=react.TOOLS, **model)
        (path, body), = unstreamed
        self.assertEqual((path, received), ("/api/chat", [{**body, "stream": True}]))  # react.chat's, streamed
        self.assertEqual((got["message"]["tool_calls"], "".join(sent)), ([CALL], "Find megd first."))


def agent(debug, stream=None, fails=None):
    """runner.Agent's model call alone (no conversation): its events, its plain calls and its streamed ones."""
    a = runner.Agent.__new__(runner.Agent)
    a.number, a.previous, a.debug, a.sent, a.plain, a.streamed = 0, None, debug, [], [], []
    a.emit = a.sent.append
    a.model = lambda messages, **model: a.plain.append(model) or {"message": {"content": "plain"}}

    def streamed(messages, on_thinking, **model):
        a.streamed.append(model)
        on_thinking("Find megd ")
        if fails:
            raise fails
        on_thinking("first.")
        return {"message": {"content": "streamed"}}
    a.state = SimpleNamespace(stream=streamed) if stream else SimpleNamespace()
    return a


class RunnerTest(unittest.TestCase):
    MODEL = {"model": "qwen3:30b", "think": True, "seed": 0, "tools": []}

    def test_a_debug_question_on_ollama_streams_its_thinking_to_the_page(self):
        a = agent(debug=True, stream=True)
        got = a.chat([], **self.MODEL)
        self.assertEqual((got, a.streamed, a.plain), ({"message": {"content": "streamed"}}, [self.MODEL], []))
        self.assertEqual([(e["type"], e.get("text")) for e in a.sent],
                         [("thinking", None), ("thinking_delta", "Find megd "), ("thinking_delta", "first.")])
        self.assertEqual({e["step"] for e in a.sent}, {1})

    def test_without_debug_or_a_stream_the_call_is_as_before(self):
        for a in (agent(debug=False, stream=True), agent(debug=True, stream=False)):
            got = a.chat([], **self.MODEL)
            self.assertEqual((got, a.plain, a.streamed), ({"message": {"content": "plain"}}, [self.MODEL], []))
            self.assertEqual([e["type"] for e in a.sent], ["thinking"])

    def test_a_stream_that_fails_is_asked_again_unstreamed(self):
        a = agent(debug=True, stream=True, fails=OSError("connection reset"))
        with patch("sys.stderr"):
            got = a.chat([], **self.MODEL)
        self.assertEqual((got, a.plain), ({"message": {"content": "plain"}}, [self.MODEL]))
        self.assertEqual([e["type"] for e in a.sent], ["thinking", "thinking_delta"])

    def test_only_the_ollama_backend_streams(self):
        live = runner.Live(None, {"run": "r"}, Path("unused"), backends={
            "qwen": runner.Backend("qwen", lambda: react.chat, {"model": "qwen3:30b"}, stream=streaming.chat),
            "sonnet": runner.Backend("sonnet", lambda: object(), {"model": "sonnet"})})
        self.assertEqual((live.state("qwen").stream, live.state("sonnet").stream), (streaming.chat, None))
        self.assertFalse(hasattr(runner.Replay(replay.Index([])).state(), "stream"))


class Recorder:
    def __init__(self):
        self.asked = []

    def ask(self, question, emit, **options):
        self.asked.append((question, options))
        return {"type": "answer", "text": question}


class WorkerTest(unittest.TestCase):
    def test_a_debug_question_reaches_the_agent_and_others_are_asked_as_before(self):
        recorder = Recorder()
        worker = workers.Worker(lambda: recorder, max_waiting=3, conversations=3, idle=60)
        session = worker.open()
        worker.submit(session.id, "one")
        worker.run_next()
        worker.submit(session.id, "two", debug=True)
        worker.run_next()
        self.assertEqual(recorder.asked, [("one", {}), ("two", {"debug": True})])


class RouteTest(Fixture):
    """A Debug question through the server in replay mode, which has no stream: the same answer and events."""

    def setUp(self):
        super().setUp()
        tools = runner.ProgressTools(self.path)
        ask = Scripted(reply(calls=[("resolve_player", {"name": "megd"})], thinking="Find megd first."),
                       reply("megD has 2 official results."))
        recorded = json.loads(json.dumps(react.run(QUESTION, tools, ask=ask, log=lambda *_: None)))
        source = runner.Replay(replay.Index([replay.Recording("run-a", "20261020", 0, [recorded])]), speed=0)
        self.client = TestClient(main.create_app(source, tools, examples=[QUESTION], static=Path(self.tmp.name) / "none"))

    def events(self, body):
        conversation = self.client.post("/api/conversations").json()["conversation_id"]
        response = self.client.post(f"/api/conversations/{conversation}/questions", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        found = []
        with self.client.stream("GET", f"/api/jobs/{response.json()['job_id']}/events") as stream:
            for line in stream.iter_lines():
                if line.startswith("data: "):
                    found.append(json.loads(line[6:]))
        return found

    def test_the_route_takes_the_debug_flag_and_replay_answers_as_without_it(self):
        plain, debug = self.events({"question": QUESTION}), self.events({"question": QUESTION, "debug": True})
        self.assertEqual([e["type"] for e in debug], [e["type"] for e in plain])
        self.assertNotIn("thinking_delta", [e["type"] for e in debug])
        self.assertEqual(next(e for e in debug if e["type"] == "answer")["text"], "megD has 2 official results.")


if __name__ == "__main__":
    unittest.main()

import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
import gemini_chat  # noqa: E402

TOOLS = [{"type": "function", "function": {"name": "resolve_player", "description": "Find a player.",
                                           "parameters": {"type": "object", "properties": {"name": {"type": "string"}}}}}]


def api_reply(*parts, reason="STOP", usage=None):
    return {"candidates": [{"content": {"role": "model", "parts": list(parts)}, "finishReason": reason}],
            "usageMetadata": usage or {"promptTokenCount": 100, "candidatesTokenCount": 10, "thoughtsTokenCount": 5}}


class Poster:
    def __init__(self, *replies):
        self.replies, self.bodies = list(replies), []

    def __call__(self, path, body, key, sleep=None):
        self.bodies.append((path, json.loads(json.dumps(body))))
        return self.replies.pop(0)


class ConversionTest(unittest.TestCase):
    def test_a_call_and_its_signature_go_back_unchanged(self):
        call = {"functionCall": {"name": "resolve_player", "args": {"name": "boomie"}, "id": "c1"},
                "thoughtSignature": "SIG"}
        poster = Poster(api_reply({"text": "Thinking it over", "thought": True}, call), api_reply({"text": "Boomie."}))
        chat = gemini_chat.GeminiChat(key="k", poster=poster)
        history = [{"role": "system", "content": "Be right."}, {"role": "user", "content": "who is boomie?"}]
        out = chat(history, model="m", tools=TOOLS)
        self.assertEqual(out["message"]["tool_calls"],
                         [{"id": "c1", "function": {"name": "resolve_player", "arguments": {"name": "boomie"}}}])
        self.assertEqual((out["message"]["thinking"], out["message"]["content"], out["eval_count"]),
                         ("Thinking it over", "", 15))
        history += [{"role": "assistant", "content": "", "tool_calls": out["message"]["tool_calls"]},
                    {"role": "tool", "tool_name": "resolve_player", "content": '{"player_id": 1}'},
                    {"role": "user", "content": "a note"}]
        chat(history, model="m", tools=TOOLS)
        path, body = poster.bodies[1]
        self.assertEqual(path, "models/m:generateContent")
        self.assertEqual(body["systemInstruction"], {"parts": [{"text": "Be right."}]})
        model_turn, results = body["contents"][1], body["contents"][2]
        self.assertEqual(model_turn["parts"][-1]["thoughtSignature"], "SIG")
        self.assertEqual(results["parts"], [
            {"functionResponse": {"name": "resolve_player", "id": "c1", "response": {"player_id": 1}}},
            {"text": "a note"}])
        self.assertEqual(body["tools"][0]["functionDeclarations"][0]["parametersJsonSchema"]["type"], "object")

    def test_a_call_the_loop_made_gets_an_id_and_the_skip_signature(self):
        history = [{"role": "user", "content": "q"},
                   {"role": "assistant", "content": "", "tool_calls": [
                       {"function": {"name": "resolve_player", "arguments": '{"name": "x"}'}}]},
                   {"role": "tool", "tool_name": "resolve_player", "content": "not json"}]
        _, contents = gemini_chat.contents(history, {})
        call = contents[1]["parts"][0]
        self.assertEqual((call["functionCall"]["id"], call["functionCall"]["args"], call["thoughtSignature"]),
                         ("loop_1_0", {"name": "x"}, gemini_chat.SKIP_SIGNATURE))
        self.assertEqual(contents[2]["parts"][0]["functionResponse"]["response"], {"output": "not json"})

    def test_an_answer_sent_back_keeps_its_parts(self):
        answer = {"text": "Boomie has 12.", "thoughtSignature": "S2"}
        poster = Poster(api_reply(answer), api_reply({"text": "Fixed."}))
        chat = gemini_chat.GeminiChat(key="k", poster=poster)
        out = chat([{"role": "user", "content": "q"}], model="m")
        chat([{"role": "user", "content": "q"}, {"role": "assistant", "content": out["message"]["content"]},
              {"role": "user", "content": "check it"}], model="m")
        self.assertEqual(poster.bodies[1][1]["contents"][1]["parts"], [answer])
        self.assertNotIn("tools", poster.bodies[1][1])

    def test_finish_reasons(self):
        self.assertEqual(gemini_chat.reply(api_reply({"text": "x"}, reason="MAX_TOKENS"))[0]["done_reason"], "length")
        self.assertEqual(gemini_chat.reply(api_reply(reason="SAFETY"))[0]["done_reason"], "refusal")
        self.assertEqual(gemini_chat.reply({"promptFeedback": {"blockReason": "OTHER"}})[0]["done_reason"], "refusal")

    def test_thinking_level_and_seed(self):
        body = gemini_chat.GeminiChat(key="k", thinking_level="low").request([{"role": "user", "content": "q"}],
                                                                            True, 3, TOOLS)
        self.assertEqual(body["generationConfig"]["seed"], 3)
        self.assertEqual(body["generationConfig"]["thinkingConfig"], {"includeThoughts": True, "thinkingLevel": "low"})


def http_error(code, body):
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(json.dumps(body).encode()))


class Opened:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return io.BytesIO(json.dumps(self.data).encode())

    def __exit__(self, *a):
        return False


class ErrorsTest(unittest.TestCase):
    LIMIT = {"error": {"code": 429, "message": "Quota exceeded for requests per minute.",
                       "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}]}}

    def test_a_short_429_is_retried_once_then_raised_as_rate_limited(self):
        waits = []
        with patch("urllib.request.urlopen", side_effect=[http_error(429, self.LIMIT), http_error(429, self.LIMIT)]):
            with self.assertRaises(gemini_chat.RateLimited) as caught:
                gemini_chat.post("p", {}, "k", sleep=waits.append)
        self.assertEqual(waits, [7.5])
        self.assertTrue(str(caught.exception.reason).startswith(gemini_chat.RATE_LIMITED))
        self.assertIsInstance(caught.exception, urllib.error.URLError)  # so the loop records it as a request error

    def test_a_long_429_is_raised_at_once(self):
        daily = {"error": {"message": "per day", "details": [{"retryDelay": "3600s"}]}}
        with patch("urllib.request.urlopen", side_effect=[http_error(429, daily)]):
            with self.assertRaises(gemini_chat.RateLimited) as caught:
                gemini_chat.post("p", {}, "k", sleep=lambda s: self.fail("waited"))
        self.assertEqual(caught.exception.retry_after, 3600)

    def test_a_429_names_its_limit_and_the_day_is_never_retried(self):
        def limit(quota_id, delay="5s"):
            return {"error": {"code": 429, "message": "Quota exceeded.", "details": [
                {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": quota_id}]},
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}]}}
        day = limit("GenerateRequestsPerDayPerProjectPerModel-FreeTier")
        with patch("urllib.request.urlopen", side_effect=[http_error(429, day)]):
            with self.assertRaises(gemini_chat.RateLimited) as caught:
                gemini_chat.post("p", {}, "k", sleep=lambda s: self.fail("waited for tomorrow"))
        self.assertEqual(caught.exception.kind, "day")
        self.assertIn("RATE_LIMITED (day)", str(caught.exception.reason))
        tokens = limit("GenerateContentInputTokensPerModelPerMinute-FreeTier", "30s")
        with patch("urllib.request.urlopen", side_effect=[http_error(429, tokens)]):
            with self.assertRaises(gemini_chat.RateLimited) as caught:
                gemini_chat.post("p", {}, "k", sleep=lambda s: None)
        self.assertEqual((caught.exception.kind, caught.exception.retry_after), ("tokens", 30))
        self.assertEqual(gemini_chat.limit_kind(json.dumps(limit("GenerateRequestsPerMinutePerProjectPerModel"))),
                         "minute")

    def test_a_5xx_is_retried(self):
        waits = []
        with patch("urllib.request.urlopen", side_effect=[http_error(503, {"error": {"message": "overloaded"}}),
                                                          Opened({"ok": 1})]):
            self.assertEqual(gemini_chat.post("p", {}, "k", sleep=waits.append), {"ok": 1})
        self.assertEqual(waits, [gemini_chat.BACKOFF[0]])

    def test_without_retries_a_5xx_is_raised_at_once(self):
        with patch("urllib.request.urlopen", side_effect=[http_error(503, {"error": {"message": "high demand"}})]):
            with self.assertRaises(urllib.error.URLError) as caught:
                gemini_chat.post("p", {}, "k", sleep=lambda s: self.fail("retried"), retries=0)
        self.assertIn("high demand", str(caught.exception))

    def test_a_400_is_a_url_error_with_its_message(self):
        with patch("urllib.request.urlopen", side_effect=[http_error(400, {"error": {"message": "bad schema"}})]):
            with self.assertRaises(urllib.error.URLError) as caught:
                gemini_chat.post("p", {}, "k", sleep=lambda s: None)
        self.assertIn("bad schema", str(caught.exception))


class CacheTest(unittest.TestCase):
    def test_the_same_question_again_sends_no_request(self):
        call = {"functionCall": {"name": "resolve_player", "args": {"name": "b"}, "id": "c1"}, "thoughtSignature": "S"}
        cache = gemini_chat.ReplyCache()
        poster = Poster(api_reply(call), api_reply({"text": "Boomie."}))

        def ask(chat):
            history = [{"role": "user", "content": "who is b?"}]
            out = chat(history, model="m", tools=TOOLS)
            history += [{"role": "assistant", "content": "", "tool_calls": out["message"]["tool_calls"]},
                        {"role": "tool", "tool_name": "resolve_player", "content": "{}"}]
            return chat(history, model="m", tools=TOOLS)["message"]["content"]
        self.assertEqual(ask(gemini_chat.GeminiChat(key="k", poster=poster, cache=cache)), "Boomie.")
        self.assertEqual(ask(gemini_chat.GeminiChat(key="k", poster=poster, cache=cache)), "Boomie.")  # no reply left
        self.assertEqual((len(poster.bodies), cache.hits, cache.misses), (2, 2, 2))

    def test_old_replies_expire_and_the_size_is_capped(self):
        now = [0]
        cache = gemini_chat.ReplyCache(size=2, ttl=10, clock=lambda: now[0])
        for k in "abc":
            cache.put(k, {"v": k})
        self.assertIsNone(cache.get("a"))
        now[0] = 11
        self.assertIsNone(cache.get("c"))

    def test_a_blocked_reply_isnt_kept(self):
        cache = gemini_chat.ReplyCache()
        chat = gemini_chat.GeminiChat(key="k", poster=Poster({"promptFeedback": {"blockReason": "SAFETY"}}), cache=cache)
        chat([{"role": "user", "content": "q"}], model="m")
        self.assertEqual(len(cache.replies), 0)


class GateTest(unittest.TestCase):
    def test_the_gate_counts_requests_sent_not_replies_from_the_cache(self):
        opened, settled = [], []

        def gate():
            opened.append(1)
            return settled.append
        cache = gemini_chat.ReplyCache()
        poster = Poster(api_reply({"text": "Boomie."}, usage={"promptTokenCount": 10600}))
        for _ in range(2):
            chat = gemini_chat.GeminiChat(key="k", poster=poster, cache=cache, gate=gate)
            out = chat([{"role": "user", "content": "who is b?"}], model="gemini-3.1-flash-lite")
        self.assertEqual((len(opened), settled), (1, [10600]))
        self.assertEqual(out["model"], "gemini-3.1-flash-lite")

    def test_a_gate_that_refuses_sends_nothing(self):
        def gate():
            raise RuntimeError("no room")
        poster = Poster()
        with self.assertRaises(RuntimeError):
            gemini_chat.GeminiChat(key="k", poster=poster, gate=gate)([{"role": "user", "content": "q"}], model="m")
        self.assertEqual(poster.bodies, [])


class EmbedTest(unittest.TestCase):
    def test_batches_of_100(self):
        seen = []

        def poster(path, body, key):
            seen.append(len(body["requests"]))
            return {"embeddings": [{"values": [1.0, 0.0]} for _ in body["requests"]]}
        self.assertEqual(len(gemini_chat.embed(["q"] * 150, key="k", poster=poster)), 150)
        self.assertEqual(seen, [100, 50])


if __name__ == "__main__":
    unittest.main()

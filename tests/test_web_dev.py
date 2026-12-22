import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "app" / "server"), str(ROOT / "agent"), str(ROOT / "ingest")]

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import devpage  # noqa: E402
import main  # noqa: E402

PASSWORD = "a long test password"
CONVERSATION = "20261221T070533Z-001"


def trace(turn, question, **more):
    call = {"name": "run_sql", "arguments": {"query": "SELECT 2"}, "seconds": 0.1,
            "observation": json.dumps({"columns": ["n"], "rows": [[2]], "row_count": 1})}
    steps = [{"step": 1, "seconds": 1.0, "model": "gemini-x", "tool_calls": [call]},
             {"step": 2, "seconds": 0.5, "model": "gemini-x", "content": "Two."}]
    return {"model": "gemini-pool", "turn": turn, "question": question, "examples": None, "steps": steps, "answer": "Two.",
            "outcome": "answered", "steps_used": 2, "model_seconds": 1.5, "tool_seconds": 0.1,
            "snapshot": {"file": "data/db/builds/b.sqlite"}, **more}


class DevPageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder, self.now = Path(self.tmp.name), 1_800_000_000
        (self.folder / "dev.html").write_text("<title>Questions</title>", encoding="utf-8")
        self.client = self.browser()

    def browser(self, password=PASSWORD):
        app = FastAPI()
        devpage.add(app, self.folder, password, self.folder, main.Limiter(3), clock=lambda: self.now)
        return TestClient(app, base_url="https://testserver")

    def save(self, *traces, name=CONVERSATION, tail=""):
        text = "".join(json.dumps(t) + "\n" for t in traces) + tail
        (self.folder / f"{name}.jsonl").write_text(text, encoding="utf-8")

    def login(self, password=PASSWORD):
        return self.client.post("/api/dev/login", json={"password": password})

    def listed(self):
        return self.client.get("/api/dev/questions").json()["questions"]

    def test_no_question_leaves_without_the_password(self):
        self.save(trace(1, "secret question"))
        for route in ("/api/dev/questions", f"/api/dev/conversations/{CONVERSATION}"):
            for cookie in (None, "", "x", "9999999999.", "9999999999.é", f"9999999999.{'0' * 64}"):
                headers = {"cookie": f"{devpage.COOKIE}={cookie}".encode()} if cookie is not None else {}
                found = self.client.get(route, headers=headers)
                self.assertEqual(found.status_code, 401, (route, cookie))
                self.assertNotIn("secret question", found.text)
        self.assertEqual(self.client.get("/dev").status_code, 200)

    def test_the_login_lasts_until_it_expires_or_the_password_changes(self):
        found = self.login()
        for part in ("HttpOnly", "Secure", "SameSite=strict"):
            self.assertIn(part, found.headers["set-cookie"])
        self.assertEqual(self.client.get("/api/dev/questions").status_code, 200)
        cookie = {"cookie": f"{devpage.COOKIE}={self.client.cookies[devpage.COOKIE]}"}
        self.assertEqual(self.browser().get("/api/dev/questions", headers=cookie).status_code, 200)  # a restart
        self.assertEqual(self.browser("another password").get("/api/dev/questions", headers=cookie).status_code, 401)
        self.now += devpage.DAYS * 86400
        self.assertEqual(self.browser().get("/api/dev/questions", headers=cookie).status_code, 401)

    def test_wrong_passwords_are_limited_and_right_ones_are_not(self):
        self.assertEqual([self.login().status_code for _ in range(5)], [200] * 5)
        self.assertEqual([self.login("wrong").status_code for _ in range(4)], [401, 401, 401, 429])
        self.assertEqual(self.login().status_code, 429)

    def test_every_question_is_listed_newest_first(self):
        self.save(trace(1, "first", asked_at="2027-01-01T10:00:00+00:00"),
                  trace(2, "third", asked_at="2027-01-01T12:00:00+00:00"))
        self.save(trace(1, "second", asked_at="2027-01-01T11:00:00+00:00"), name="20261221T070533Z-002")
        self.login()
        found = self.listed()
        self.assertEqual([q["question"] for q in found], ["third", "second", "first"])
        self.assertEqual({k: found[0][k] for k in ("turn", "outcome", "models", "steps", "seconds", "flags", "approximate")},
                         {"turn": 2, "outcome": "answered", "models": ["gemini-x"], "steps": 2, "seconds": 1.6, "flags": [],
                          "approximate": False})

    def test_a_question_saved_without_a_time_gets_the_files_and_a_half_written_line_is_skipped(self):
        self.save(trace(1, "old"), tail='{"question": "half')
        os.utime(self.folder / f"{CONVERSATION}.jsonl", (self.now, self.now))
        self.login()
        (found,) = self.listed()
        self.assertEqual((found["asked_at"], found["approximate"]), ("2027-01-15T08:00:00+00:00", True))

    def test_a_new_question_shows_without_a_restart(self):
        self.save(trace(1, "one"))
        self.login()
        self.assertEqual(len(self.listed()), 1)
        self.save(trace(1, "one"), trace(2, "two"))
        self.assertEqual(len(self.listed()), 2)

    def test_the_flags_say_what_went_wrong(self):
        failed = trace(1, "failed", outcome="request error at step 1: 503", answer=None, steps=[])
        checked = trace(2, "checked")
        checked["steps"][1]["number_check"] = {"action": "sent back", "message": "Look it up.", "numbers": ["13"]}
        broken = trace(3, "broken")
        broken["steps"][0]["tool_calls"][0]["observation"] = json.dumps({"error": "no such column"})
        self.save(failed, checked, broken)
        self.login()
        self.assertEqual({q["question"]: [f["text"] for f in q["flags"]] for q in self.listed()},
                         {"failed": ["No answer"], "checked": ["Number check"], "broken": ["Failed lookup"]})

    def test_a_conversation_opens_as_the_debug_panels_events(self):
        self.save(trace(1, "one"), trace(2, "and in 2v2?", settled={"text": "one, in 2v2", "how": "a follow-up"}))
        self.login()
        found = self.client.get(f"/api/dev/conversations/{CONVERSATION}").json()
        self.assertEqual([[e["type"] for e in t["events"]] for t in found["turns"]],
                         [["examples", "step", "step", "answer"], ["settled", "examples", "step", "step", "answer"]])
        self.assertEqual(found["turns"][0]["events"][1]["calls"][0]["sql"], ["SELECT 2"])
        for name in ("20261221T070533Z-999", "..%2Fsecret", "header"):
            self.assertEqual(self.client.get(f"/api/dev/conversations/{name}").status_code, 404)


class AccessTest(unittest.TestCase):
    def test_the_page_is_off_without_a_long_enough_password(self):
        with patch("builtins.print"):
            self.assertEqual([main.dev_access(p) for p in (None, "", "  ", "short")], [None] * 4)
            self.assertEqual(main.dev_access(f" {PASSWORD}\n")["password"], PASSWORD)


if __name__ == "__main__":
    unittest.main()

"""The agent's chat on the Gemini API (2026-12-21): a third model backend, beside Ollama's and the Anthropic one, so
the public site can answer without the user's GPU or a paid key. GeminiChat is called as react.chat is, with the
loop's history in Ollama's message format, and returns a reply shaped as Ollama's /api/chat response, so the loop, its
checks and the traces don't change. It talks to the REST API with the standard library, so the hosted server needs no
SDK. The key is GEMINI_API_KEY, from .env (react.load_env) or the host's secrets, never written anywhere else.

The boundary, both ways:
- Out: the system message becomes the system instruction; the tools, the same schemas the MCP server offers, become
  function declarations with their JSON schemas as they are. An assistant message becomes the model's parts as the
  API returned them (kept, found again by the reply's first call id, or by its text), so each function call goes back
  with its thought signature, which Gemini 3 models require. A message the loop wrote itself (the calls it makes for
  the model, react.Conversation.look_up) is built from its fields, each call with an id from its place in the history
  and the signature the API documents for calls it didn't make. The tool messages after it become one user turn of
  function responses, in the order of the calls, with any note the loop adds after them as text.
- Back: the text, the thought summaries, and the function calls with their ids; the usage as prompt_eval_count,
  prompt_eval_cached_count and eval_count (output and thought tokens), with the raw usage beside them.

Errors: a 429 names the limit it hit (limit_kind: requests a minute, input tokens a minute, or requests a day). One
for the minute is retried once if the API asks for a short wait; then, or at once for the day, it's raised as
RateLimited, a URLError whose text starts with RATE_LIMITED and its kind, which the loop records as the question's
outcome ("request error ...") and the web app turns into "busy, try again in a minute" or "come back tomorrow". The
model pool (pool.py) catches it first and moves the question to another model. A 5xx or a dropped connection is
retried with a backoff, then raised as a URLError too. A reply the API blocks for safety ends the question as refused
(react.ending)."""

import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict
import urllib.error
import urllib.request

API = "https://generativelanguage.googleapis.com/v1beta"
MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
EMBED_MODEL = os.environ.get("GEMINI_EMBED_MODEL", "gemini-embedding-001")
MAX_TOKENS = 16000
REQUEST_SECONDS = 120
RATE_LIMITED = "RATE_LIMITED"  # the start of a RateLimited error's text, which the web app looks for
SKIP_SIGNATURE = "skip_thought_signature_validator"  # the API's documented signature for a call the model didn't make
SHORT_WAIT = 12  # seconds: a 429 asking to wait this long or less is retried once
BACKOFF = (2, 5, 10)  # seconds between retries of a 5xx or a dropped connection
REFUSED = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "IMAGE_SAFETY"}


class RateLimited(urllib.error.URLError):
    """A 429 after the retry, or the model pool with no room: kind is "minute", "tokens" (a minute's input tokens) or
    "day"; retry_after is the wait the API asked for, in seconds, or None."""

    def __init__(self, detail, retry_after=None, kind="minute"):
        super().__init__(f"{RATE_LIMITED} ({kind}): {detail}")
        self.retry_after, self.kind = retry_after, kind


def api_key():
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY isn't set: add it to .env (see .env.example)")
    return key


def post(path, body, key, timeout=REQUEST_SECONDS, sleep=time.sleep, retry_limited=True, retries=len(BACKOFF)):
    """A request to the API, as parsed JSON, retried as the module docstring says. retry_limited: whether a 429 asking
    for a short wait is retried; retries: how often a 5xx or a dropped connection is. The model pool turns both off
    where another model can answer at once."""
    data = json.dumps(body).encode("utf-8")
    waited_once = False
    for attempt in range(retries + 1):
        request = urllib.request.Request(f"{API}/{path}", data=data, method="POST",
                                         headers={"Content-Type": "application/json", "x-goog-api-key": key})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")
            if e.code == 429:
                wait, kind = retry_delay(text), limit_kind(text)
                if retry_limited and kind != "day" and not waited_once and wait is not None and wait <= SHORT_WAIT:
                    waited_once = True
                    sleep(wait + 0.5)
                    continue
                raise RateLimited(f"the Gemini API's limit ({short(text)})", wait, kind) from None
            if e.code >= 500 and attempt < retries:
                sleep(BACKOFF[attempt])
                continue
            raise urllib.error.URLError(f"Gemini API {e.code}: {short(text)}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt < retries:
                sleep(BACKOFF[attempt])
                continue
            raise urllib.error.URLError(f"Gemini API unreachable: {e}") from None
    raise urllib.error.URLError("Gemini API: no reply after retries")


def retry_delay(text):
    """The wait a 429's RetryInfo asks for, in seconds, or None."""
    found = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', text or "")
    return float(found.group(1)) if found else None


def limit_kind(text):
    """The limit a 429's QuotaFailure names: "day" (requests a day), "tokens" (input tokens a minute), else "minute"."""
    ids = " ".join(re.findall(r'"quotaId"\s*:\s*"([^"]+)"', text or ""))
    return "day" if "PerDay" in ids else "tokens" if "Token" in ids else "minute"


def short(text, width=300):
    """An error body's message, in short."""
    try:
        text = json.loads(text)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        pass
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[:width] + "..."


def declarations(tools):
    """The loop's tools, Ollama function schemas, as Gemini function declarations, in the same order."""
    return [{"functionDeclarations": [
        {"name": t["function"]["name"], "description": t["function"].get("description", ""),
         "parametersJsonSchema": t["function"].get("parameters") or {"type": "object", "properties": {}}}
        for t in tools]}] if tools else []


def arguments(value):
    """A tool call's arguments as a dict: Ollama's are a dict or JSON text."""
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def call_ids(message, index):
    """The ids of an assistant message's calls: the API's, or, for a call the loop made itself, one from its place in
    the history, the same in every request."""
    return [c.get("id") or f"loop_{index}_{j}" for j, c in enumerate(message.get("tool_calls") or [])]


def model_parts(message, index, kept):
    """An assistant message's parts: as the API returned them (kept), else built from its fields."""
    ids = call_ids(message, index)
    if ids and ids[0] in kept:
        return kept[ids[0]]
    text = (message.get("content") or "").strip()
    if not ids and text in kept:
        return kept[text]
    parts = [{"text": message["content"]}] if text else []
    parts += [{"functionCall": {"name": c["function"]["name"], "args": arguments(c["function"].get("arguments")),
                                "id": i}, "thoughtSignature": SKIP_SIGNATURE}
              for i, c in zip(ids, message.get("tool_calls") or [])]
    return parts or [{"text": "(no reply)"}]


def response(text):
    """A tool's observation as a function response: its JSON object, or the text under "output"."""
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return {"output": text}
    return value if isinstance(value, dict) else {"output": value}


def contents(messages, kept):
    """The loop's history as (system instruction, contents) for generateContent (the module docstring)."""
    system, out, pending = [], [], []
    for index, m in enumerate(messages):
        if m["role"] == "system":
            system.append({"text": m["content"]})
            continue
        if m["role"] == "assistant":
            out.append({"role": "model", "parts": model_parts(m, index, kept)})
            pending = list(zip(call_ids(m, index), [c["function"]["name"] for c in m.get("tool_calls") or []]))
            continue
        text = m.get("content") or "(empty)"
        if m["role"] == "tool" and pending:
            call_id, name = pending.pop(0)
            part = {"functionResponse": {"name": m.get("tool_name") or name, "id": call_id, "response": response(text)}}
        else:
            part = {"text": text}
        if out and out[-1]["role"] == "user":
            out[-1]["parts"].append(part)
        else:
            out.append({"role": "user", "parts": [part]})
    return ({"parts": system} if system else None), out


def reply(data):
    """A generateContent response as the loop reads Ollama's, and the model's parts to keep."""
    candidate = (data.get("candidates") or [{}])[0]
    parts = (candidate.get("content") or {}).get("parts") or []
    usage = data.get("usageMetadata") or {}
    reason = candidate.get("finishReason") or ("SAFETY" if (data.get("promptFeedback") or {}).get("blockReason") else "")
    done = "length" if reason == "MAX_TOKENS" else "refusal" if reason in REFUSED else "stop"
    calls = [{"id": p["functionCall"].get("id") or f"call_{i}",
              "function": {"name": p["functionCall"]["name"], "arguments": p["functionCall"].get("args") or {}}}
             for i, p in enumerate(parts) if "functionCall" in p]
    out = {"message": {"role": "assistant",
                       "content": "".join(p.get("text", "") for p in parts if "text" in p and not p.get("thought")),
                       "thinking": "\n\n".join(p["text"] for p in parts if p.get("thought") and p.get("text")),
                       "tool_calls": calls},
           "done_reason": done, "prompt_eval_count": usage.get("promptTokenCount"),
           "prompt_eval_cached_count": usage.get("cachedContentTokenCount", 0),
           "eval_count": (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0),
           "usage": usage}
    # a call the API returned without an id gets one here, and its kept parts carry it, so the history matches
    for p, call in zip([p for p in parts if "functionCall" in p], calls):
        p["functionCall"]["id"] = call["id"]
    return out, parts


class ReplyCache:
    """The API's replies by request, shared by every conversation of a server, so an identical question costs no
    request (the free tier's limits) and answers at once. A question asked again sends the same requests in the
    same order (the same prompt, examples and tool results, at seed 0), so each of its steps is found here, and the
    loop still runs the tools and keeps the conversation, so a follow-up works as after any answer. A new build
    changes the tool results, so its questions miss. At most `size` replies, each for `ttl` seconds."""

    def __init__(self, size=2000, ttl=12 * 3600, clock=time.monotonic):
        self.size, self.ttl, self.clock = size, ttl, clock
        self.replies, self.lock = OrderedDict(), threading.Lock()
        self.hits = self.misses = 0

    @staticmethod
    def key(path, body):
        return hashlib.sha256((path + json.dumps(body, sort_keys=True, ensure_ascii=False)).encode("utf-8")).hexdigest()

    def __contains__(self, key):
        """Whether a reply is kept for the key, without counting a hit or a miss."""
        with self.lock:
            found = self.replies.get(key)
            return found is not None and self.clock() - found[0] <= self.ttl

    def get(self, key):
        with self.lock:
            found = self.replies.get(key)
            if found is None or self.clock() - found[0] > self.ttl:
                self.replies.pop(key, None)
                self.misses += 1
                return None
            self.replies.move_to_end(key)
            self.hits += 1
            return json.loads(found[1])  # a copy: reply() changes the parts it keeps

    def put(self, key, data):
        with self.lock:
            self.replies[key] = (self.clock(), json.dumps(data))
            self.replies.move_to_end(key)
            while len(self.replies) > self.size:
                self.replies.popitem(last=False)


class GeminiChat:
    """react.chat's stand-in on the Gemini API, called with the loop's history, model, think, seed and tools. It keeps
    each reply's parts (kept) to send back unchanged; one per conversation and model. cache: a ReplyCache shared by a
    server's conversations, or None. gate: called before a request goes out (not for a cached reply), by the model
    pool to count it (pool.PoolChat): it may raise, and its result is called with the request's real input tokens.
    thinking_level: the API's thinkingLevel (minimal, low, medium, high), or None for the model's default
    (GEMINI_THINKING_LEVEL)."""

    def __init__(self, key=None, thinking_level=None, max_tokens=MAX_TOKENS, sleep=time.sleep, poster=post, cache=None,
                 gate=None):
        self.key, self.max_tokens, self.sleep, self.post, self.cache = key, max_tokens, sleep, poster, cache
        self.gate = gate
        self.thinking_level = thinking_level or os.environ.get("GEMINI_THINKING_LEVEL") or None
        self.kept = {}

    def request(self, messages, think, seed, tools):
        """The generateContent request body for the loop's history."""
        system, history = contents(messages, self.kept)
        thinking = {"includeThoughts": bool(think)}
        if self.thinking_level:
            thinking["thinkingLevel"] = self.thinking_level
        body = {"contents": history, "tools": declarations(tools),
                "generationConfig": {"maxOutputTokens": self.max_tokens, "seed": seed, "thinkingConfig": thinking}}
        if system:
            body["systemInstruction"] = system
        if not body["tools"]:
            del body["tools"]
        return body

    def __call__(self, messages, model=MODEL, think=True, seed=0, tools=()):
        self.key = self.key or api_key()
        path, body = f"models/{model}:generateContent", self.request(messages, think, seed, tools)
        key = self.cache.key(path, body) if self.cache is not None else None
        data = self.cache.get(key) if key else None
        if data is None:
            settle = self.gate() if self.gate is not None else None
            data = self.post(path, body, self.key, sleep=self.sleep)
            if settle:
                settle((data.get("usageMetadata") or {}).get("promptTokenCount"))
            if key and (data.get("candidates") or [{}])[0].get("content"):  # never a blocked or empty reply
                self.cache.put(key, data)
        out, parts = reply(data)
        out["model"] = model
        if out["message"]["tool_calls"]:
            self.kept[out["message"]["tool_calls"][0]["id"]] = parts
        elif out["message"]["content"].strip():
            self.kept[out["message"]["content"].strip()] = parts
        return out

    def describe(self):
        """How the backend asks, for a run's header."""
        return {"backend": "gemini", "thinking_level": self.thinking_level or "model default",
                "max_tokens": self.max_tokens, "api": API}


def embed(texts, key=None, model=EMBED_MODEL, task="SEMANTIC_SIMILARITY", poster=post):
    """The texts' embeddings from the Gemini API, in order (batchEmbedContents), for retrieval without Ollama."""
    key = key or api_key()
    texts = list(texts)
    out = []
    for start in range(0, len(texts), 100):  # the API takes at most 100 texts a request
        batch = texts[start:start + 100]
        data = poster(f"models/{model}:batchEmbedContents", {"requests": [
            {"model": f"models/{model}", "content": {"parts": [{"text": t}]}, "taskType": task} for t in batch]}, key)
        out += [e["values"] for e in data["embeddings"]]
    return out

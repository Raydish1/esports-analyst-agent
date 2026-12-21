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

Errors: a 429 (the free tier's per-minute or per-day limit) is retried once if the API asks for a short wait, then
raised as RateLimited, a URLError whose text starts with RATE_LIMITED, which the loop records as the question's
outcome ("request error ...") and the web app turns into a "busy, try again in a minute" message. A 5xx or a dropped
connection is retried with a backoff, then raised as a URLError too. A reply the API blocks for safety ends the
question as refused (react.ending)."""

import json
import os
import re
import time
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
    """The API's 429 after the retry: a per-minute or per-day limit. retry_after is the wait the API asked for, in
    seconds, or None."""

    def __init__(self, detail, retry_after=None):
        super().__init__(f"{RATE_LIMITED}: the Gemini API's rate limit ({detail})")
        self.retry_after = retry_after


def api_key():
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY isn't set: add it to .env (see .env.example)")
    return key


def post(path, body, key, timeout=REQUEST_SECONDS, sleep=time.sleep):
    """A request to the API, as parsed JSON, retried as the module docstring says."""
    data = json.dumps(body).encode("utf-8")
    waited_once = False
    for attempt in range(len(BACKOFF) + 1):
        request = urllib.request.Request(f"{API}/{path}", data=data, method="POST",
                                         headers={"Content-Type": "application/json", "x-goog-api-key": key})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")
            if e.code == 429:
                wait = retry_delay(text)
                if not waited_once and wait is not None and wait <= SHORT_WAIT:
                    waited_once = True
                    sleep(wait + 0.5)
                    continue
                raise RateLimited(short(text), wait) from None
            if e.code >= 500 and attempt < len(BACKOFF):
                sleep(BACKOFF[attempt])
                continue
            raise urllib.error.URLError(f"Gemini API {e.code}: {short(text)}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt < len(BACKOFF):
                sleep(BACKOFF[attempt])
                continue
            raise urllib.error.URLError(f"Gemini API unreachable: {e}") from None
    raise urllib.error.URLError("Gemini API: no reply after retries")


def retry_delay(text):
    """The wait a 429's RetryInfo asks for, in seconds, or None."""
    found = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', text or "")
    return float(found.group(1)) if found else None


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


class GeminiChat:
    """react.chat's stand-in on the Gemini API, called with the loop's history, model, think, seed and tools. It keeps
    each reply's parts (kept) to send back unchanged; one per conversation. thinking_level: the API's thinkingLevel
    (minimal, low, medium, high), or None for the model's default (GEMINI_THINKING_LEVEL)."""

    def __init__(self, key=None, thinking_level=None, max_tokens=MAX_TOKENS, sleep=time.sleep, poster=post):
        self.key, self.max_tokens, self.sleep, self.post = key, max_tokens, sleep, poster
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
        data = self.post(f"models/{model}:generateContent", self.request(messages, think, seed, tools), self.key,
                         sleep=self.sleep)
        out, parts = reply(data)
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

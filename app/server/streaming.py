"""The model call for a question asked with the Debug switch on, on the Ollama backend: react.chat's request with
"stream" on, so the page can show each step's thinking as the model writes it (events.thinking_delta).

The reply it returns is the one react.chat returns for the same request: the chunks' thinking, content and tool calls
put back together, with the last chunk's counts. So the loop, its checks and the transcripts see no difference, and
nothing in agent/ changes. The runner falls back to react.chat if the stream fails (runner.Agent.chat)."""

import json
import os
import time
import urllib.request

import react

FLUSH_CHARS, FLUSH_SECONDS = 48, 0.15  # how much thinking, or how long, before a piece goes to the page


class Incomplete(ValueError):
    """A stream that ended before its last chunk ("done": true)."""


def payload(messages, model=react.MODEL, think=True, seed=0, tools=react.TOOLS):
    """react.chat's request body, streamed."""
    return {"model": model, "stream": True, "think": think, "tools": tools, "messages": messages,
            "options": {**react.OPTIONS, "seed": seed}}


def assembled(chunks, on_thinking=None, clock=time.monotonic):
    """The reply react.chat would return, from the stream's chunks (parsed JSON objects). The thinking goes to
    on_thinking as it comes, in pieces of FLUSH_CHARS characters or every FLUSH_SECONDS, and the rest at the end."""
    thinking, content, calls, pending, last, flushed = [], [], [], [], None, clock()
    for chunk in chunks:
        if chunk.get("error"):
            raise ValueError(f"the model server: {chunk['error']}")
        message = chunk.get("message") or {}
        if message.get("thinking"):
            thinking.append(message["thinking"])
            pending.append(message["thinking"])
        content.append(message.get("content") or "")
        calls.extend(message.get("tool_calls") or [])
        if on_thinking and pending and (sum(map(len, pending)) >= FLUSH_CHARS or clock() - flushed >= FLUSH_SECONDS):
            on_thinking("".join(pending))
            pending, flushed = [], clock()
        if chunk.get("done"):
            last = chunk
            break
    if on_thinking and pending:
        on_thinking("".join(pending))
    if last is None:
        raise Incomplete("the stream ended before its last chunk")
    message = {"role": "assistant", "content": "".join(content), "thinking": "".join(thinking)}
    if calls:
        message["tool_calls"] = calls
    return {**{k: v for k, v in last.items() if k != "message"}, "message": message}


def chat(messages, on_thinking, **model):
    """react.chat, streamed: the same request with "stream" on, its thinking sent to on_thinking as it comes. Returns
    the reply put back together (assembled)."""
    url = os.environ["OLLAMA_BASE_URL"].rstrip("/") + "/api/chat"
    body = json.dumps(payload(messages, **model)).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=react.REQUEST_SECONDS) as response:
        return assembled((json.loads(line) for line in response if line.strip()), on_thinking)

"""What a Gemini request's input tokens are made of (2026-12-21), for deciding whether to trim the prompt so models with
small tokens-a-minute limits (Gemma 4: 16K, Groq's GPT-OSS 120B: 8K) could join the web app's pool. A measurement
only: nothing in the agent changes.

    py -3.14 eval/token_makeup.py [RUN] [--model gemini-3.5-flash-lite]

It replays each question of a provider comparison run (eval/compare_providers.py; default 20261221-pool-models, the
model's traces) through the real loop and tools on eval-v1, giving the model's recorded replies and the retrieved
examples back in order, so the loop rebuilds the very requests the run sent, and no model is asked. Each part is then
counted with the API's countTokens: the system prompt and the tool schemas (the same in every request), the worked
examples and the question in the first request, and, in the question's last request, the tool results and the rest
the loop added (the model's calls and answers, the loop's notes). It writes eval/results/<RUN>-tokens.md."""

import argparse
import copy
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "ingest"))
sys.modules.setdefault("heldout_checks", types.SimpleNamespace(CHECKS={}))

import gemini_chat  # noqa: E402
import react  # noqa: E402

RAW = ROOT / "data" / "experiments"
RESULTS = ROOT / "eval" / "results"


class Replay:
    """The model, played back: each request is kept (the body GeminiChat would send) and answered with the next
    recorded step."""

    def __init__(self, trace):
        self.steps, self.bodies, self.builder = list(trace["steps"]), [], gemini_chat.GeminiChat(key="unused")

    def __call__(self, messages, model=None, think=True, seed=0, tools=()):
        self.bodies.append(self.builder.request(messages, think, seed, tools))
        step = self.steps.pop(0)
        calls = [{"id": f"call_{len(self.bodies)}_{i}", "function": {"name": c["name"], "arguments": c["arguments"]}}
                 for i, c in enumerate(step["tool_calls"]) if not c.get("forced")]
        return {"message": {"role": "assistant", "content": step["content"], "thinking": step["thinking"],
                            "tool_calls": calls}, "done_reason": step["done_reason"]}


class Examples:
    """The run's retrieval for the question, given back as it was."""

    def __init__(self, found):
        self.found = found

    def retrieve(self, text, *args, **kwargs):
        return self.found


def count(model, key, body):
    request = {"model": f"models/{model}", **{k: v for k, v in body.items() if k != "generationConfig"}}
    return gemini_chat.post(f"models/{model}:countTokens", {"generateContentRequest": request}, key)["totalTokens"]


def without_results(body):
    """The body with every tool result emptied."""
    out = copy.deepcopy(body)
    for content in out["contents"]:
        for part in content["parts"]:
            if "functionResponse" in part:
                part["functionResponse"]["response"] = {}
    return out


def measure(run, model):
    react.load_env()
    key = gemini_chat.api_key()
    tools = react.Tools()
    traces = [json.loads(line) for line in (RAW / run / f"{model}.jsonl").read_text(encoding="utf-8").splitlines()]
    rows, constant = [], None
    for trace in traces:
        played = Replay(trace)
        react.run(trace["question"], tools, ask=played, retriever=Examples(trace["examples"]), log=lambda *_: None,
                  model=model, think=True, seed=0)
        first, last = played.bodies[0], played.bodies[-1]
        if constant is None:
            bare = {"contents": [{"role": "user", "parts": [{"text": "x"}]}]}
            plain = count(model, key, bare)
            constant = {"system": count(model, key, {**bare, "systemInstruction": first["systemInstruction"]}) - plain,
                        "tools": count(model, key, {**bare, "tools": first["tools"]}) - plain}
        opening = count(model, key, {"contents": first["contents"]})
        question = count(model, key, {"contents": [{"role": "user", "parts": [{"text": trace["question"]}]}]})
        total_first = count(model, key, first)
        total_last = count(model, key, last) if len(played.bodies) > 1 else total_first
        results = total_last - count(model, key, without_results(last)) if len(played.bodies) > 1 else 0
        rows.append({"id": trace["id"], "requests": len(played.bodies), "first": total_first,
                     "measured": trace["steps"][0].get("prompt_tokens"), "examples": opening - question,
                     "question": question, "last": total_last, "results": results,
                     "rest": total_last - total_first - results})
    return constant, rows


def page(run, model, constant, rows):
    n = len(rows)

    def mean(k):
        return round(sum(r[k] for r in rows) / n)
    first = mean("first")
    lines = [f"# What a request is made of: run {run}, {model}", "",
             f"Each part's input tokens, counted with the API's countTokens on the requests the run sent, rebuilt by"
             f" replaying its recorded replies through the loop (eval/token_makeup.py). {n} questions.", "",
             "## The first request of a question", "",
             "| Part | Tokens | Share |", "|---|---|---|",
             f"| System prompt | {constant['system']:,} | {constant['system'] / first:.0%} |",
             f"| Tool schemas ({len(react.Tools().offered)} tools) | {constant['tools']:,} | {constant['tools'] / first:.0%} |",
             f"| Worked examples (mean) | {mean('examples'):,} | {mean('examples') / first:.0%} |",
             f"| The question (mean) | {mean('question'):,} | {mean('question') / first:.0%} |",
             f"| **Total (mean)** | **{first:,}** | |", "",
             (f"The run's own count for the first request is the same, {mean('measured'):,} on average, so the rebuilt"
              " requests are the ones it sent." if mean("measured") == first else
              f"The run's own count for the first request was {mean('measured'):,} on average, {first - mean('measured'):+,}"
              " from the rebuilt requests', which carry the skip value where the run's carried the model's thought"
              " signatures."), "",
             "## Later requests", "",
             f"By its last request a question carried {mean('last'):,} tokens on average: {mean('results'):,} more in"
             f" tool results and {mean('rest'):,} in the model's calls and answers and the loop's notes.", "",
             "| Question | Requests | First | Examples | Question | Last | Tool results | Calls, answers, notes |",
             "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['id']} | {r['requests']} | {r['first']:,} | {r['examples']:,} | {r['question']:,} |"
                     f" {r['last']:,} | {r['results']:,} | {r['rest']:,} |")
    text = "\n".join(lines) + "\n"
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"{run}-tokens.md").write_text(text, encoding="utf-8")
    return text


def main(argv=None):
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("run", nargs="?", default="20261221-pool-models")
    parser.add_argument("--model", default="gemini-3.5-flash-lite")
    args = parser.parse_args(argv)
    constant, rows = measure(args.run, args.model)
    print(page(args.run, args.model, constant, rows))


if __name__ == "__main__":
    main()

"""The model providers the agent can answer with (2026-12-21), behind one small interface, so the web app, ask.py and
the evaluation scripts pick one by name instead of each knowing every backend:
- gemini: the Gemini API's free tier (gemini_chat.py), GEMINI_API_KEY; no GPU and no cost. The default. It answers on
  a pool of free models, each question on the one with the most room (pool.py); gemini:<model> is one of them alone.
- anthropic: Claude Sonnet on the Messages API (anthropic_chat.py), ANTHROPIC_API_KEY; paid per question.
- ollama: qwen3:30b on the user's own GPU through OLLAMA_BASE_URL (react.chat).
LLM_PROVIDER picks the default (gemini when it isn't set). Every chat is called as react.chat is and returns a reply in
Ollama's /api/chat shape, so the loop, its checks and the traces don't change with the provider. The keys come from
.env (react.load_env) or the host's secrets, never from code."""

import os
from dataclasses import dataclass, field
from typing import Callable

DEFAULT = "gemini"
NAMES = ("gemini", "anthropic", "ollama")


@dataclass
class Provider:
    """One provider: its name, the label a page shows, the settings the loop passes its chat (model, think, seed),
    a maker of its chat (one per conversation: the API backends keep each reply's thinking or signatures), whether it
    costs per question, the environment it needs, and whether retrieval's embeddings need the Ollama server."""
    name: str
    label: str
    model: dict
    make: Callable
    paid: bool = False
    needs: tuple = ()
    local: bool = False  # it runs on the user's own GPU (Ollama)
    extra: dict = field(default_factory=dict)

    def missing(self):
        """The environment variables it needs that aren't set, or []."""
        return [k for k in self.needs if not os.environ.get(k, "").strip()]


def default_name():
    name = os.environ.get("LLM_PROVIDER", "").strip().lower() or DEFAULT
    if name not in NAMES:
        raise ValueError(f"LLM_PROVIDER is {name!r}: use one of {', '.join(NAMES)}.")
    return name


def get(name=None, seed=0):
    """The provider by name (default: LLM_PROVIDER, else gemini). "gemini:<model>" is one Gemini model by its id, for
    the evaluation scripts, and is named by the model (so are its traces' files)."""
    name = (name or default_name()).lower()
    if name == "gemini":
        import pool
        return Provider("gemini", f"{pool.LABEL} (free)", {"model": pool.NAME, "think": True, "seed": seed},
                        lambda: pool.PoolChat(pool.shared()), needs=("GEMINI_API_KEY",))
    if name.startswith("gemini:"):
        import gemini_chat
        model = name.partition(":")[2] or gemini_chat.MODEL
        return Provider(model, f"{model} (free)", {"model": model, "think": True, "seed": seed}, gemini_chat.GeminiChat,
                        needs=("GEMINI_API_KEY",))
    if name == "anthropic":
        import anthropic_chat
        return Provider("anthropic", f"{anthropic_chat.MODEL} (API, paid)",
                        {"model": anthropic_chat.MODEL, "think": True, "seed": seed}, anthropic_chat.AnthropicChat,
                        paid=True, needs=("ANTHROPIC_API_KEY",))
    if name == "ollama":
        import react
        return Provider("ollama", f"{react.MODEL} (local)", {"model": react.MODEL, "think": True, "seed": seed},
                        lambda: react.chat, needs=("OLLAMA_BASE_URL",), local=True)
    raise ValueError(f"No provider {name!r}: use one of {', '.join(NAMES)}.")


# Retrieval of worked examples, which embeds each question: with nomic-embed-text on the Ollama server (Chroma,
# retrieval.Retriever), as every measurement so far, or with Gemini's embedding (retrieval.MemoryRetriever), which
# needs neither Ollama nor Chroma, for the hosted server. RETRIEVAL_EMBED picks it (ollama or gemini); unset, it's
# ollama when OLLAMA_BASE_URL is set, else gemini.
# Set as nomic's was, at the 10th percentile of the best relevant example's similarity on the evaluation set
# (eval/questions/shapes.toml): 0.82 with gemini-embedding-001, which then has a helpful example in the top 3 for
# 36 of 39 questions (nomic: 32 of 39 at 0.70), and 39 of 39 at 0.80 (2026-12-21).
GEMINI_THRESHOLD = float(os.environ.get("GEMINI_THRESHOLD", "0.82"))


def embedding():
    chosen = os.environ.get("RETRIEVAL_EMBED", "").strip().lower()
    if chosen:
        if chosen not in ("ollama", "gemini"):
            raise ValueError(f"RETRIEVAL_EMBED is {chosen!r}: use ollama or gemini.")
        return chosen
    return "ollama" if os.environ.get("OLLAMA_BASE_URL", "").strip() else "gemini"


def retriever(on, fail, embed=None):
    """The example retriever when examples are on, or None; fail(message) when it can't be made. embed: ollama or
    gemini (default: embedding())."""
    if not on:
        return None
    import retrieval
    if (embed or embedding()) == "gemini":
        import gemini_chat
        try:
            return retrieval.MemoryRetriever(gemini_chat.embed, gemini_chat.EMBED_MODEL, GEMINI_THRESHOLD,
                                             cache=retrieval.ROOT / "data" / "rag")
        except Exception as e:  # noqa: BLE001  the API down or the key wrong: say so at startup
            fail(f"Retrieval with Gemini's embedding failed: {type(e).__name__}: {e}")
    import react
    return react.retriever_or_exit(True, fail)


def retrieval_header(on, embed=None):
    """How a run retrieves examples, for its header."""
    if not on:
        return "off"
    import retrieval
    if (embed or embedding()) == "gemini":
        import gemini_chat
        return {"model": gemini_chat.EMBED_MODEL, "store": "memory", "threshold": GEMINI_THRESHOLD, "k": retrieval.K,
                "candidates": retrieval.CANDIDATES, "lambda": retrieval.LAMBDA, "bank": len(retrieval.load())}
    import react
    return react.examples_header(True)


def header(run_id, provider, title, examples_on, seed=0, embed=None):
    """What a session was made with, as react.run_header gives it, for a provider that may run without the Ollama
    server or the eval-v1 snapshot (the hosted server has neither): for Ollama, react.run_header itself, which also
    checks the server is reachable."""
    import react
    if provider.local:
        return react.run_header(run_id, seeds=[seed], title=title, examples=retrieval_header(examples_on, embed))
    chat = provider.make()
    return {"run": run_id, "title": title, "ollama": "not used", "model": provider.model["model"],
            "variant": provider.name, "think": provider.model.get("think", True), "seeds": [seed],
            "options": chat.describe() if hasattr(chat, "describe") else {}, "max_steps": react.MAX_STEPS,
            "sql_seconds": react.SQL_SECONDS, "token_budget": react.TOKEN_BUDGET,
            "snapshot": {"file": react.SNAPSHOT.relative_to(react.ROOT).as_posix()},  # a web app names its database
            "retrieval": retrieval_header(examples_on, embed)}


def ollama_up(timeout=4):
    """Whether the Ollama server at OLLAMA_BASE_URL answers: the user's GPU, which is off at times."""
    import json
    import urllib.request
    url = os.environ.get("OLLAMA_BASE_URL", "").strip().rstrip("/")
    if not url:
        return False
    try:
        with urllib.request.urlopen(url + "/api/version", timeout=timeout) as response:
            return bool(json.load(response).get("version"))
    except Exception:  # noqa: BLE001  unreachable, refused, timed out or not Ollama
        return False

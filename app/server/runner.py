"""One conversation's agent, for the worker: react.Conversation with the hooks the page needs, and the model it asks.

- The model call is wrapped, so the page hears "what it is doing" before each step. A question asked with the Debug
  switch on, on a backend that can stream (Ollama: streaming.chat), also sends each step's thinking as it's written.
- ProgressTools reports each tool call as it starts; the step itself comes from on_step once it finishes.
- Replay mode (replay.py) gives each turn its recording's replies and examples; live mode (Live) asks the model
  server, as ask.py does.

The worker runs one question at a time, so one shared ProgressTools serves every conversation.
"""

import sys
import threading
from dataclasses import dataclass
from typing import Callable

import ask as asking
import react

import events
import figures
import replay


class ProgressTools(react.Tools):
    """react.Tools that tells the question running in this thread when a call starts (listen(listener), each call as
    listener(name, arguments)). Loaded once and shared by every conversation, since the name index takes a while; the
    worker answers several questions at once, each in its own thread, so each listens in its own."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.local = threading.local()

    def listen(self, listener):
        self.local.listener = listener

    def call(self, name, arguments):
        listener = getattr(self.local, "listener", None)
        if listener:
            listener(name, react.parsed(arguments))
        return super().call(name, arguments)


class NoRecording(LookupError):
    pass


class Agent:
    """One conversation. ask(question, emit) answers a question, sending the page its events through emit, and returns
    the answer event."""

    def __init__(self, tools, source, cards=None, backend=None):
        self.tools, self.source, self.cards, self.backend = tools, source, cards, backend
        self.emit, self.number, self.model, self.trace, self.previous = None, 0, None, None, None
        self.debug = False
        self.start()

    def start(self):
        """A conversation from the beginning (also after an error, which can leave it half-way through a turn)."""
        self.state = self.source.state(self.backend)
        self.names = {}  # player IDs the conversation's tools returned, to their names: for the progress labels
        self.conversation = react.Conversation(self.tools, ask=self.chat, log=lambda *_: None, on_step=self.stepped,
                                               retriever=self.state.retriever, on_examples=self.examples,
                                               **(getattr(self.state, "model", None) or self.source.model))
        settle = self.conversation.settle  # wrapped on this instance, so the page sees the settled text (Debug)

        def settled(message):
            out = settle(message)
            if out.text != message and self.emit:
                self.emit(events.settled(message, out.text, out.how))
            return out
        self.conversation.settle = settled

    def chat(self, messages, **model):
        self.number += 1
        self.emit(events.thinking(self.number, self.previous))
        stream = getattr(self.state, "stream", None) if self.debug else None
        if stream:  # the same request, streamed, so the Debug panel shows the thinking as it's written
            number = self.number
            try:
                return stream(messages, lambda text: self.emit(events.thinking_delta(number, text)), **model)
            except (OSError, ValueError) as e:  # then unstreamed, as without Debug
                print(f"Step {number} didn't stream ({type(e).__name__}: {e}); asking without streaming",
                      file=sys.stderr)
        return self.model(messages, **model)

    def stepped(self, step):
        self.previous = step
        events.player_names(step, self.names)
        self.emit(events.step(step))

    def examples(self, found):
        self.emit(events.examples(found))

    def started(self, name, arguments):
        self.emit(events.tool_started(self.number, name, arguments, self.names))

    def claim(self):
        """True when this conversation's next question can start now, else why not (pool.Full): the model pool has no
        room for it. A model with no quota of the web app's can always start."""
        chat = getattr(self.state, "chat", None)
        got = chat.claim() if hasattr(chat, "claim") else True
        return got if hasattr(got, "kind") else True

    def ask(self, question, emit, debug=False):
        self.emit, self.number, self.trace, self.previous, self.debug = emit, 0, None, None, debug
        chat = getattr(self.state, "chat", None)  # the question's, kept: an error starts the conversation over
        self.tools.listen(self.started)
        try:
            self.model, about = self.source.begin(self.state, question)
            trace = self.trace = self.state.ask(self.conversation, question)
            out = events.answer(trace)
            extra = self.source.end(self.state, self.model)
            if about or extra:
                out["replay"] = {**(about or {}), **(extra or {})}
            return out
        except Exception:
            self.start()
            raise
        finally:
            self.tools.listen(None)
            if hasattr(chat, "release"):
                chat.release()  # what the question held on its model goes back


    def figures(self):
        """The stat cards for the last answer, built from the app's own template calls (figures.Cards), or []."""
        return self.cards.build(self.trace) if self.cards and self.trace else []

    def shown(self, cards):
        """Tell the agent what the page showed beside the last answer (react.Conversation.shown), as one line
        (figures.summary), so a follow-up about a card's figure has it; and keep it in the transcript."""
        line = figures.summary(cards)
        if line:
            self.conversation.shown(line)
            self.state.shown(line)


class ReplayState:
    def __init__(self):
        self.asked, self.recording, self.retriever = [], None, replay.ReplayRetriever()

    def ask(self, conversation, question):
        return conversation.ask(question)

    def shown(self, line):
        pass  # a replay has no transcript


class Replay:
    """Replay mode: each question's recorded replies, found by the conversation's questions so far (replay.Index)."""

    model = {"model": react.MODEL, "think": True, "seed": 0}
    mode = "replay"

    def __init__(self, index, speed=0.1, most=2.0):
        self.index, self.speed, self.most = index, speed, most

    def state(self, backend=None):
        return ReplayState()

    def choices(self):
        return []

    def begin(self, state, question):
        asked = [*state.asked, question]
        found = self.index.match(asked, state.recording)
        if found is None:
            raise NoRecording("There's no recording of this question in replay mode. Pick one of the example questions."
                              if len(asked) == 1 else
                              "There's no recording of this follow-up after the questions before it in replay mode.")
        state.asked, state.recording = asked, found
        trace = found.turns[len(asked) - 1]
        state.retriever.trace = trace
        return replay.ReplayModel(trace, self.speed, self.most), {"source": found.source, "seed": found.seed}

    def end(self, state, model):
        if model.left:
            used = len(model.steps) - model.left
            return {"mismatch": f"The current agent finished at step {used}; the recording went on to step"
                                f" {len(model.steps)}: the agent has changed since it was recorded."}
        return None


class LiveState:
    """A live conversation, whose transcript (ask.Session's format) is rewritten after each question."""

    def __init__(self, retriever, path, header):
        self.retriever, self.path, self.header, self.session = retriever, path, header, None

    def ask(self, conversation, question):
        if self.session is None or self.session.conversation is not conversation:
            self.session = asking.Session(conversation, self.path, self.header)
        return self.session.ask(question)

    def shown(self, line):
        """The transcript's last turn gets the line too (Session keeps its own copy of each trace)."""
        if self.session and self.session.traces:
            self.session.traces[-1]["shown"] = line
            self.session.save()


@dataclass
class Backend:
    """A model the page can pick for a conversation: its label, a maker of its chat (one per conversation, since the
    Anthropic backend keeps each reply's thinking blocks), the model settings the loop passes it, and the same chat
    streamed, for the Debug panel (stream(messages, on_thinking, **model); Ollama's only: streaming.chat)."""
    label: str
    make: Callable
    model: dict
    stream: Callable = None
    disabled: str = None  # why the page shows it grayed out (a public site, the GPU off), or None: it can be picked


class Live:
    """Live mode: the model server at OLLAMA_BASE_URL (react.chat), with ask.py's settings, and the retriever of worked
    examples (retrieval.Retriever, or None without examples). Transcripts go to folder/<start>-<n>.md and .jsonl.
    backends: the models the page offers, by id, the first usable one the default (default: react.MODEL on Ollama
    alone), and those it shows grayed out (Backend.disabled); a conversation keeps the one it was opened with."""

    mode = "live"

    def __init__(self, retriever, header, folder, chat=react.chat, seed=0, backends=None):
        self.retriever, self.header, self.folder = retriever, header, folder
        self.model = {"model": react.MODEL, "think": True, "seed": seed}
        self.backends = backends or {"qwen": Backend(react.MODEL, lambda: chat, self.model)}
        self.count = 0

    def choices(self):
        return [{"id": key, "label": b.label, **({"disabled": b.disabled} if b.disabled else {})}
                for key, b in self.backends.items()]

    def usable(self, backend):
        return backend in self.backends and not self.backends[backend].disabled

    def state(self, backend=None):
        key = backend if self.usable(backend) else next(k for k in self.backends if self.usable(k))
        chosen = self.backends[key]
        self.count += 1
        header = {**self.header, "model": chosen.model["model"], "backend": key}
        state = LiveState(self.retriever, self.folder / f"{self.header['run']}-{self.count:03d}", header)
        state.chat, state.model, state.stream = chosen.make(), chosen.model, chosen.stream
        return state

    def begin(self, state, question):
        return state.chat, None

    def end(self, state, model):
        return None

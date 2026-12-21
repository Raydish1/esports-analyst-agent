"""The model providers side by side (2026-12-21): a fixed list of 10 questions from the evaluation set, each asked of
every provider (agent/providers.py: gemini, anthropic, ollama) through the same agent, tools, prompt and retrieval, on
eval-v1, whose verified answers the page shows beside them. For choosing the public site's model, not a measurement
for the report: one seed, 10 questions.

    py -3.14 eval/compare_providers.py run [--providers gemini anthropic ollama] [--run NAME] [--examples on|off]
    py -3.14 eval/compare_providers.py report RUN

A provider can also be one Gemini model by its id, gemini:<model> (gemini:gemini-3.1-flash-lite), to compare the
models of the web app's free pool.

run asks each available provider (a key not set, or the Ollama server not answering, skips it, and says so), one
conversation per question, and appends each trace to data/experiments/<RUN>/<provider>.jsonl in the harness's format,
so a rerun resumes. report writes eval/results/<RUN>-providers.md: per provider, how many answered and passed the
harness's automatic stages (1, the names and events looked up; 2, the results the agent saw hold the answer), steps and
model seconds; then each question with the verified answer and every provider's answer. Whether an answer is right is
for the reader to judge against the verified one: the automatic stages don't read the answer's wording.

Retrieval is the same for every provider: nomic-embed-text when the Ollama server answers, else Gemini's embedding
(RETRIEVAL_EMBED overrides). The held-out set is never loaded: its checks module is stubbed before the harness is
imported, and only questions.toml is read."""

import argparse
import json
import os
import sys
import time
import tomllib
import types
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "ingest"))
sys.path.insert(0, str(ROOT / "eval"))
sys.modules.setdefault("heldout_checks", types.SimpleNamespace(CHECKS={}))  # never load the held-out set's answers

import providers  # noqa: E402
import react  # noqa: E402

QUESTIONS = ROOT / "eval" / "questions" / "questions.toml"
RAW = ROOT / "data" / "experiments"
RESULTS = ROOT / "eval" / "results"
# The fixed list: player records (q02, q06), head-to-heads (q04, q08), the dominance rule (q11), an event's winner
# (q13), a cancelled event (q30), rankings (q37, q40) and earnings with a figure missing (q45); all verified "yes"
IDS = ["q02", "q04", "q06", "q08", "q11", "q13", "q30", "q37", "q40", "q45"]
RATE_WAIT, TRIES = 65, 4  # a rate-limited question waits a minute and tries again


def questions(ids=IDS):
    with open(QUESTIONS, "rb") as f:
        found = {q["id"]: q for q in tomllib.load(f)["question"]}
    return [{**found[i], "set": "existing"} for i in ids]


def available(names, ollama_up):
    """(provider, None) for each provider that can answer here, (provider, why) for each that can't."""
    out = []
    for name in names:
        provider = providers.get(name)
        why = (f"{', '.join(provider.missing())} not set" if provider.missing()
               else "the Ollama server isn't answering" if provider.local and not ollama_up else None)
        out.append((provider, why))
    return out


def run(names, run_id, examples_on, log=print, ids=IDS, pause=0):
    react.load_env()
    up = providers.ollama_up()
    embed = providers.embedding() if os.environ.get("RETRIEVAL_EMBED") else ("ollama" if up else "gemini")
    retriever = providers.retriever(examples_on, lambda m: sys.exit(m), embed=embed)
    tools = react.Tools()
    out = RAW / run_id
    out.mkdir(parents=True, exist_ok=True)
    asked = questions(ids)
    for provider, why in available(names, up):
        if why:
            log(f"{provider.name}: skipped ({why})")
            continue
        path = out / f"{provider.name}.jsonl"
        done = {json.loads(line)["id"] for line in path.read_text(encoding="utf-8").splitlines()} if path.exists() else set()
        header = providers.header(run_id, provider, f"Providers compared: {provider.name}", examples_on, embed=embed)
        (out / f"{provider.name}-header.json").write_text(json.dumps({**header, "backend": provider.name,
                                                                      "arm": "on" if examples_on else "off"},
                                                                     indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        for n, q in enumerate(asked):
            if q["id"] in done:
                continue
            if n and pause:  # a model allowing a few requests a minute: no question is refused and asked again
                time.sleep(pause)
            for attempt in range(1, TRIES + 1):
                begun = time.monotonic()
                trace = react.run(q["question"], tools, ask=provider.make(), retriever=retriever, log=lambda *_: None,
                                  **provider.model)
                if "RATE_LIMITED" not in (trace.get("outcome") or "") or attempt == TRIES:
                    break
                log(f"  {provider.name} {q['id']}: rate limited; waiting {RATE_WAIT} s")
                time.sleep(RATE_WAIT)
            record = {"id": q["id"], "number": q["id"], "set": "existing", "seed": 0, **trace,
                      "wall_seconds": round(time.monotonic() - begun, 1)}
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            log(f"  {provider.name} {q['id']}: {trace['outcome']} in {trace['steps_used']} steps,"
                f" {trace['model_seconds']} s")
    return run_id


def cell(text, width=None):
    text = " ".join((text or "—").split()).replace("|", "\\|")
    return text if width is None or len(text) <= width else text[:width] + "…"


def report(run_id):
    """The side-by-side page (the module docstring), as markdown; also returned."""
    import sqlite3
    import harness  # after the held-out stub, so only the evaluation set's checks load
    folder = RAW / run_id
    db = sqlite3.connect(react.SNAPSHOT.resolve().as_uri() + "?mode=ro", uri=True)
    names = dict(db.execute("SELECT player_id, name FROM players"))
    runs = {}
    for path in sorted(folder.glob("*.jsonl")):
        traces = {t["id"]: t for t in map(json.loads, path.read_text(encoding="utf-8").splitlines())}
        runs[path.stem] = {q["id"]: (traces[q["id"]], harness.stage1(q, traces[q["id"]], db),
                                     harness.stage2(q, traces[q["id"]], names)) for q in questions() if q["id"] in traces}
    db.close()
    asked = [q for q in questions() if any(q["id"] in found for found in runs.values())]
    lines = [f"# Providers side by side: run {run_id}", "",
             "The same agent, tools, prompt and retrieval on eval-v1, one conversation per question, seed 0"
             " (eval/compare_providers.py). Stage 1: the names and events were looked up right. Stage 2: the results"
             " the agent saw hold the answer. Neither reads the answer's wording: judge it against the verified"
             " answer below.", "",
             "| Provider | Answered | Stage 1 passed | Stage 2 passed | Steps per question | Model s per question |",
             "|---|---|---|---|---|---|"]
    for name, found in runs.items():
        n = len(found) or 1
        answered = sum(t["outcome"] == "answered" for t, _, _ in found.values())
        s1 = sum(a["result"] in ("pass", "n/a") for _, a, _ in found.values())
        s2 = sum(b["result"] in ("pass", "n/a") for _, _, b in found.values())
        steps = sum(t.get("steps_used") or 0 for t, _, _ in found.values()) / n
        seconds = sum(t.get("model_seconds") or 0 for t, _, _ in found.values()) / n
        lines.append(f"| {name} | {answered} of {len(found)} | {s1} | {s2} | {steps:.1f} | {seconds:.1f} |")
    for q in asked:
        lines += ["", f"## {q['id']}: {q['question']}", "", f"**Verified answer (Cortex, eval-v1):** {cell(q['answer'])}", ""]
        for name, found in runs.items():
            if q["id"] not in found:
                lines.append(f"- **{name}**: not asked")
                continue
            t, a, b = found[q["id"]]
            stages = f"stage 1 {a['result']}, stage 2 {b['result']}"
            said = t["answer"] if t.get("answer") else f"(no answer: {t.get('outcome')})"
            lines.append(f"- **{name}** ({stages}; {t.get('steps_used')} steps, {t.get('model_seconds')} s): {cell(said)}")
    text = "\n".join(lines) + "\n"
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"{run_id}-providers.md").write_text(text, encoding="utf-8")
    return text


def provider_name(text):
    try:
        providers.get(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None
    return text


def main(argv=None):
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    go = commands.add_parser("run", help="ask the 10 questions of each provider")
    go.add_argument("--providers", nargs="+", type=provider_name, default=list(providers.NAMES),
                    help=f"{', '.join(providers.NAMES)}, or gemini:<model>")
    go.add_argument("--run", help="the run's name (default: <UTC time>-providers); an existing run resumes")
    go.add_argument("--examples", choices=["on", "off"], default="on")
    go.add_argument("--ids", nargs="+", choices=IDS, default=IDS, help="some of the 10 questions")
    go.add_argument("--pause", type=float, default=0, help="seconds between questions, for a model with a small"
                                                           " per-minute limit")
    show = commands.add_parser("report", help="write the side-by-side page for a run")
    show.add_argument("run")
    args = parser.parse_args(argv)
    if args.command == "run":
        run_id = args.run or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-providers"
        run(args.providers, run_id, args.examples == "on", ids=args.ids, pause=args.pause)
        report(run_id)
        print(f"eval/results/{run_id}-providers.md")
    else:
        report(args.run)
        print(f"eval/results/{args.run}-providers.md")


if __name__ == "__main__":
    main()

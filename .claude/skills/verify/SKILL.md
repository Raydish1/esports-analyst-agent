---
name: verify
description: How to check a change to Brawlhalla Cortex before committing it, for the agent, the web app and its stat cards, or the database builder, and which runs need the user's OK first. Use after editing code, a prompt, a view, a worked example or a curation file, and before any commit.
---

# Verify a change

Run the tests for what you changed, then the checks for that part of the project. Run every command from the repository's root. In your report, say what you ran and what it showed.

## Tests, for every change

Run the test files that cover the change:

```bash
py -3.14 -m unittest discover -s tests -p test_settling.py
```

- To find the test files for a module, search for its import: `grep -lE "(import|from) figures" tests/*.py`.
- Use `py -3.14`, which has every package. The other Python (`python`, 3.12) skips the tests that need Chroma, LangGraph or the Anthropic SDK.
- Go through `discover`. `python -m unittest tests.test_settling` fails, because some test files import a helper from `tests/`. A pattern can match several files, such as `-p "test_web*.py"`.
- The whole suite takes several minutes here. GitHub runs it on every push in about a minute, and `gh run list --workflow tests.yml --limit 3` shows the results.
- GitHub skips the 12 tests that need the database or Windows. They're in `test_web_figures.py`, `test_agent.py`, `test_harness.py` and `test_builds.py`, so run those here when they cover your change.

## The agent (`agent/`)

These checks need no model:

| After a change to | Run | Expect |
|---|---|---|
| the number check or the name filter | `python eval/harness.py replay 20261121-final-questions` | It flags nothing in the 135 runs. Read each case it flags: it's a false alarm unless the answer is wrong. |
| a template, a worked example or a new view | `py -3.14 agent/retrieval.py check` | 0 examples with problems, after about 90 seconds |
| a query tool or a new view | `python eval/result_checks.py` | all checks pass, after about 20 seconds |

They read eval-v1, which keeps its own version of every view it already has. So they don't test a change to an existing view. For that, make a build, as the builder's section says.

Then ask one or two real questions that show the change, and read each step:

```bash
RETRIEVAL_EMBED=gemini py -3.14 agent/ask.py --trace "who won worlds 2019 1v1"
```

A question takes about 40 seconds and about 3 requests of Gemini's free quota, which the live site can share. `RETRIEVAL_EMBED=gemini` finds the worked examples without the Ollama server. Without it, when that server is off, each question waits 30 seconds and then runs without examples.

`ask.py` reads eval-v1, which has no bracket rounds and no results after 2026-09-27. To check a change on the live build, use the web app.

## The web app and its cards (`app/`)

No test runs the page's JavaScript, so these steps are the only check for a change in `app/static/`.

1. Start the server with `preview_start` and the name `web-preview` (`.claude/launch.json`). It replays recorded answers through the real loop and tools on the live build, so it needs no model. If port 8000 is taken, the user may be serving the site from it. Leave that server alone, and start `cards-preview` on port 8003.
2. Wait until `/healthz` returns `{"ok":true}`, which can take a minute.
3. Ask a recorded question that draws the card you need. The first three are buttons under the chat. Type the last one.

   | Question | Cards |
   |---|---|
   | who won worlds 2019 1v1 | a leaderboard and a bracket |
   | whats bbballoonboy's 1v1 record vs impala | a head-to-head and its sets |
   | rank the top 5 players by official 1v1 wins | a leaderboard |
   | How many medals does Balloonboy have? | one player's lifetime stats |

4. Open **How I got this** under the card, and check the card's figures against the tool results there. Don't check them against the answer. The replies were recorded in November 2026 and the live build has newer results, so some of their numbers are out of date.
5. Check that the card's 1v1 and 2v2 switches work, and that the browser console has no errors.
6. Take a screenshot of the result. If the layout changed, take one at 375 pixels wide too.
7. Stop the server you started.

To draw one card without a question, open `/preview.html?player=<player_id>`, `/preview.html?team=<id>,<id>` for a partnership, or `/preview.html?teams=<id>,<id>,<id>,<id>` for two teams. That page loads `broadcast.js` but not `cards.js`, so check a change to `cards.js` on the main page.

To check something that only a live model shows, start `stream-live`, which runs on port 8005, and ask one or two questions.

The MCP server has no tests. It serves the agent's tools, and draws its cards with the same `figures.py` and `broadcast.js`. After a change to one of those or to `app/server/mcp_server.py`, run `py -3.14 app/server/main.py --mcp --port 8007` in the background and wait for `/healthz`. Then call a tool that uses the change at `http://127.0.0.1:8007/mcp/` with the `mcp` package's client (`streamablehttp_client`), and stop the server.

## The builder (`ingest/`, `curation/`)

A build reads only cached responses, so it makes no requests. A change to an existing view needs a build to take effect: the app adds the views a build lacks, but never replaces one it has.

1. Make a dev build of a few awkward events. It takes about 20 seconds and never goes live.

   ```bash
   python ingest/build.py --dev
   ```

   Then build everything without going live. This takes about two minutes, and the log ends with the build's ID and whether its checks passed.

   ```bash
   python ingest/build.py --no-publish
   ```

2. Compare the build with the live one, which takes about a minute. Only the tables your change is about should differ. A view also differs if someone changed it, even only its comments, after the live build was made.

   ```bash
   python ingest/build.py compare live <build ID>
   ```

3. Run the target questions on both. Newer results changed some of the expected answers, so compare the two outputs instead of looking for 10 of 10. A difference between them comes from your change.

   ```bash
   python ingest/target_questions.py
   python ingest/target_questions.py --build data/db/builds/<build ID>.sqlite
   ```

4. Read `data/reports/<build ID>/report.md`.

Without `--no-publish`, a build that passes its checks goes live on the user's own web app at once, so do that only when the task is to publish. The Fly site gets a new build only when someone uploads it (`deploy/README.md`).

For a change to the fetcher, run its tests. `python ingest/crawl.py status` shows every stage and makes no requests.

## Ask the user first

Give the user the command and what it costs, and wait for their yes:

- **An evaluation with a model**, such as `py -3.14 eval/harness.py run --ids q13 q22 --seeds 0 --backend gemini`. The 45 questions at three seeds (`--existing --seeds 0 1 2`) take about 350 to 400 requests of one Gemini model's 500 a day, or 35 to 55 minutes on the Ollama server. A Gemini run paces itself, never saves a refused question as a wrong answer, and stops when the day's requests are gone; `--run <run ID>` resumes it. `eval/conversations.py run` and `eval/audit.py run` play the conversations and the audit set on Ollama.
- **A fetch**: any `ingest/crawl.py` stage other than `status`.
- **A deploy**: `fly deploy`, a new data bundle, or a change to Fly's secrets.
- **A frozen snapshot**: `python ingest/build.py freeze <name>`. A name can't be used twice.

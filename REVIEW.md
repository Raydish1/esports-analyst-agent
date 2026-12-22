# Review instructions

Cortex is a public site that answers questions about Brawlhalla esports results. The worst bug here is a wrong answer that looks right.

## What counts as Important

- **An answer that says something no tool returned.** This covers any number, name, player ID or claim that now gets past the checks in `agent/`.
- **A broken counting rule.** The rules are the domain definitions in `CLAUDE.md` and the comments in `ingest/views.sql`. Examples are a DQ counted as a loss, a missing payout shown as $0, and a community event counted as an official one.
- **Private data made public.** Nothing from `data/` or `.env` may reach git, and no API key or server address may reach a log or the page.
- **A visitor who can spend the user's money or GPU time.** With `--public`, visitors can pick only the free Gemini models, and each visitor has an hourly limit.
- **A query that can do more than read.** Anyone can call `run_sql` through the MCP server, so it must stay read-only, refuse `ATTACH` and stop at its time limit.
- **Text that can become HTML.** Player names and answers come from outside, so the page adds them with `textContent` only.
- **Weaker checks.** A deleted or loosened test, a build check that no longer blocks, or a changed answer in `eval/questions/` is Important unless the change says why.

Style, naming and refactoring are nits at most.

## Show the case that goes wrong

For each finding, name a question, player or event that now gets a wrong result, and say what the result is. If the database is available, run the query to confirm it.

## Do not report

- Anything the Tests workflow already catches.
- Files that scripts write: `app/static/demo/demo.json`, `docs/figures/` and the review pages in `eval/questions/` (`*review.md`).
- Wording in `docs/`, unless it says something false about the code.

## Always check

- A change to the agent has an entry in `docs/experiments.md`.
- A new or changed view stays fast when filtered by one player, as `CLAUDE.md` describes.
- A worked example names no player or event from the evaluation questions.

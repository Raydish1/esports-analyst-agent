# Brawlhalla Cortex (esports-analyst-agent)

Cortex answers plain-English questions about official Brawlhalla esports results. It looks the answer up with SQL in our own database, checks its own answer in code, and draws stat cards. It began as a CMU capstone, now submitted. Since 2026-12-21 it's a personal, public project, and what people ask on the live site (https://brawlhalla-cortex.fly.dev) drives the changes.

Keep this file to about 100 lines: rules and decisions that the code doesn't show. Measurements go in `docs/experiments.md`, open work in `docs/open-items.md`, and what a file does in its docstring.

## Working here

- Explain a significant design before you build it. Work in small steps, one commit each, and report after each step for review. Commit only when the user has given the go-ahead for the task.
- Before you commit a change, check it the way the `verify` skill describes.
- Work goes on `claude/web-app`, which holds everything. Push after every commit (`git push origin HEAD:claude/web-app`), because the user follows progress on GitHub. Never force-push.
- `main` is the public default branch. Fast-forward it to `claude/web-app` only when the user asks. Run `/code-review origin/main...claude/web-app` first, which follows the copy of `REVIEW.md` on `main`. GitHub accepts only a commit that has passed the Tests workflow, and refuses force pushes.
- Ask the user before any of these:
  - A fetch beyond a small pilot, or a new crawl stage. The user starts long fetches in PowerShell, with a log under `data/`, so give them the exact command. After a pilot, report the requests, time, cache size, record counts, errors, and an estimate for the full run. Full runs of crawl stages 3 and 4 are on hold.
  - An evaluation run with a model. Gemini's free quota is counted per Google project, so a run can use up the live site's day. A run on Ollama takes the user's GPU server, which their own live web app may be using. Sonnet costs money.
  - `fly deploy`, or anything else that changes the live site. A push to GitHub deploys nothing.
- API keys and the Ollama server's address live only in `.env` (`.env.example` has the names) and, for the live site, in Fly's secrets.
- `.claude/settings.json` blocks opening `.env` and the Fly and Ollama keys in the home folder, force pushes, merging a pull request, deleting `data/`, and the git commands that throw away uncommitted work. It asks the user before a push to `main`, a deploy or a crawl. The programs still read `.env` themselves. If a rule blocks something the user needs, give them the command and don't work around the rule.
- Each session that edits code at the same time as another needs its own worktree. The database is only in the main folder, so link it from PowerShell: `cmd /c mklink /J <worktree>\data <main folder>\data`. To run the agent there, link `.env` too, with `mklink /H`. Before you remove a worktree, remove the link with `cmd /c rmdir <worktree>\data`.

## Data

- The source is the official Brawlhalla Esports Stats API (https://www.docs.brawltools.com/v2/pages/), not the in-game API at api.brawlhalla.com. The start.gg and Challengermode APIs add brackets, standings, former names and prize payouts. Esports Earnings fills gaps in career earnings.
- Never commit anything under `data/`: the API responses and the built databases. The sources allow public use of their data, not redistribution (`DATA.md`), and this repo is public. The files in `curation/`, the event list in `docs/schema-proposal.md` and the Esports Earnings snapshot are in git by the user's decision.
- The fetcher is our own Python client. Don't replace it with the Node SDK (`@bmg-esports/sdk`), which hides status codes, times out after 5 seconds and never retries.
- `data/db/eval/eval-v1.sqlite` is the frozen evaluation database. Never change or rebuild it, because the verified answers hold only for it. A later freeze gets a new name, `eval-v2`. It has no bracket rounds, so the agent's prompt and tools leave them out there on purpose.
- `agent/ask.py` and the evaluations read eval-v1. The web app reads the live build, which `data/db/current.json` names. A build goes live only if its checks pass.
- The views (`ingest/views.sql`) hold the counting rules and reusable blocks, never the answer to one question. A view must stay fast when filtered by a player, so put no window function or GROUP BY between that filter and the indexed tables. The head-to-head views are fast only with a literal player ID, so look the IDs up first.

## Changing the agent

- The agent never states a fact that no tool returned. The checks in `agent/` enforce that for numbers, names, player IDs and claims. Read `docs/agent-mechanisms.md` before you change a check, a template or the prompt.
- Fix the mechanism behind a failure, not the one question that showed it. New failures come from the live site's transcripts (`/data/experiments/web/` on the Fly volume).
- Replay a new check on the recorded runs in `data/experiments/`, and read its false alarms, before you measure it with a model.
- The 45 questions on eval-v1 are the regression check. The held-out set was read on 2026-11-17, so it can't measure new changes. Measuring those takes new held-out questions.
- Log every agent change in `docs/experiments.md`, newest first: what prompted it, what changed, how it was measured, and what was decided.
- Edit `eval/questions/*.toml`, never the review pages beside them, which scripts write. A worked example (`agent/examples/examples.toml`) never names a player or an event from the evaluation questions.
- Run the agent with the x64 Python (`py -3.14`), because Chroma has no build for Windows ARM64. Without it, pass `--examples off`. Time queries on it too: it's slower than the ARM64 Python.
- The web app's servers share `data/rag/chroma`. A run with a different example bank needs its own store, so give it a worktree with its own `data/rag`.

## Curation

- Low-impact cases (no official wins, medals or top placements): follow the evidence, and write it in the row's note.
- High-impact cases (a win, a medal, a top 8, or a player in a region's top 100 PR): bring them to the user. Flag the ones from outside NA, so the user can ask someone from that scene.
- `data/review/merge_candidates.csv` lists the pairs of player records to review. A pair that's one person goes in `player_merges.csv`, and one that isn't goes in `merge_rejections.csv`. The user decides the high-impact pairs before eval-v2 is frozen, because a merge can change verified answers.

## Domain definitions (decided)
- Data scope for now: official events only (`isOfficial: true`); community events are left out.
- "Major" means an official event (`is_official`) for now, and that's the agent's default filter. Answers say "official events" rather than "majors", so it's clear what was counted.
- Tiers are deferred. `curation/tiers.csv` is a skeleton (an example scale, with a default tier per auto-detected event family), and nothing reads it or depends on it yet.
- A "medal" is a top-3 placement (1st, 2nd or 3rd) at an official event; community events don't count.
- Crew battles count as 1v1. In head-to-heads, a crew battle match counts only if it's stored as a one-on-one game. Other non-standard formats (3v3, Triples, Brawlball, Kung Foot, Volleybrawl, etc.) count toward neither 1v1 nor 2v2.
- A tournament split into phases (e.g. Swiss stage + Top 8 Finals) counts once, using the last phase reached.
- "The last event a player entered" counts every official event. If the newest is a side format (Kung Foot, Triples, etc.), the answer also gives the newest 1v1 or 2v2 event.
- A tournament win's dominance is measured by games lost across the run: the fewest is the most dominant (3-0 in every set, then one dropped game, and so on). Ties go to fewer sets dropped, then to more games won.
  - A run with any unscored set (below) ranks after every fully scored run (decided 2026-10-05).
  - If such a run would have ranked near the top on its scored games alone, the answer mentions it in one line, so it isn't silently buried.
- An official event that wasn't held (`events.status = 'cancelled'`, such as CEO Dreamland 2020, cancelled due to COVID-19): answers say it wasn't held, not that its results are missing.
- An event whose standings are wrong (`events.status = 'placements_unreliable'`; so far SEA League Week 1/4, 2017, where start.gg placed 24 entrants 1st): its placements are left out of results (wins, medals, top 8s), its matches still count, and answers say why (decided 2026-10-06).
- A DQ (a `-1` game score) or a forfeit (a Challengermode match with no scores, which the Stats API shows as 0-0) is a no-contest, flagged by `matches.is_no_contest`. It counts as neither a win nor a loss and contributes no games.
- A DQ'd set is never a played set, whether the DQ came first or after playing (decided 2026-12-27). It's left out of everything built from sets, and counts only toward a player's DQ total.
- A player DQ'd from a tournament if their last set there was a DQ they lost (decided 2026-12-27). The sets they played before it still count. No-shows are only part of that total.
- "Went 0-2" means no played set won and two lost at a tournament; an opponent's DQ isn't a win (decided 2026-12-27, replacing the rule of 2026-12-26). "Finished last" is 0-2 without getting through a round by an opponent's DQ either. Crew battles are left out.
- A no-show is a result where the player never played a set, only DQs or forfeits (`v_no_shows`). It keeps its placement, and "not counting DQs" leaves it out. An answer mentions DQs and no-shows only when the question is about them or it names such a placement, never in a general profile or stat card (decided 2026-12-30). A player disqualified after playing a set isn't one.
- A set with a reported winner but no game score (259 start.gg sets, mostly 2017–2019) counts as a win and a loss (decided 2026-10-05). Unlike a forfeit, it was played. Its games are unknown, not zero:
  - game-based stats (games won or lost, game win rates, dominance) leave it out of the game counts;
  - the affected result is flagged: "includes sets with no recorded score";
  - a win with unscored sets never looks like a perfect run.
- 2v2 prize amounts are per team; each player gets half. Crew battle prizes are per crew; each player gets a third.
- People often use names other than a player's current display name ("marckiemoo" is Marckiem00, "Hexo" is Hexoo, "flower" or "flowers" is flowerVS). The API's search also misses inactive players (Boomie is player 146606). Resolve players against our own data, not only the API search. Decided names go in `curation/player_aliases.csv`, and duplicate records of one person in `curation/player_merges.csv`.

## Decisions on earnings and placements

- Career earnings come from the Stats API first, else from the Esports Earnings snapshot of 2026-10-04, which isn't refreshed. Each figure keeps its source and date.
- Tournament prizes come from start.gg's payouts. For Challengermode's events they come from the split in the tournament's description, accepted automatically only when it adds up to the stated total. Never estimate a payout from a total prize pool.
- Missing isn't zero. When an event has no payout data, or a player has no career figure, say so.
- Placements come from start.gg's standings and Challengermode's entrant lists, and matches from the event brackets. Never derive a placement from a bracket.

## Where to read more

The README has the folder layout and how to run everything. In `docs/`:

- `experiments.md`: every experiment and what it decided, newest first. `open-items.md`: what's still open.
- `agent-walkthrough.md`: how the agent works, step by step. `agent-mechanisms.md`: why each check exists.
- `build-plan.md`: how the builder works. `schema-proposal.md`: the schema's design. Where they differ, the build plan is newer.
- `api-survey.md` and `platform-api-survey.md`: what each API returns, with its bugs and gaps.
- `public-demo.md` and `deploy/README.md`: running the site at home and on Fly.
- `web-app-proposal.md` and `stat-cards-proposal.md`: the design of the page and of the cards.
- `code-notes.md` and `history.md`: notes on each file and the project's history, moved out of this file on 2026-12-21.

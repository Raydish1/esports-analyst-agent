# Open items

What's still open. When an item is settled, delete it here and log the result in [`experiments.md`](experiments.md).

The next step is to improve the agent from the live site's feedback.

## From the live site

- **0-2 finishes** (the user, 2026-12-26): a player who lost two sets and won none, out of the double elimination
  bracket. No tool counts them. "Players with the most 0-2" was answered with sets lost 2-0, and "finished a tournament
  with 0 wins 2 loses" with placements of 33rd or lower. In 1v1, tedam was given 79 and 52, and has 5. To decide:
  whether a run with a win by the opponent's DQ is a 0-2. Of the 49,957 such runs in standard events, most have one.
- An answer can keep a player's ID when the name before it is bold: "**sandstorm** (74433)".
- **Past Power Rankings** (the user, 2026-12-26). "Was diddy ever PR'd" now gets "I can't tell from this data". The
  answer should also give the evidence for or against it from the player's own results: placements, wins over high
  seeds, losses to players who placed well, and how recent they were, since points last about a year. It must stay
  evidence, not a claim that they were ranked, which the claim check on past rankings sends back.
  - saorax.com/pr has past rankings by event back to 2017, and a documented API (https://api.saorax.com, no key). They're
    its developer's estimates from start.gg and Challengermode results, not official lists, and it says they aim to be
    close down to the top 200. It states no terms of use, so ask before the site relies on it.
  - Its formula: a result's points are (placement + best 3 wins by the loser's seed + first 2 losses by how far the
    winner went) x the event's weight (Worlds 2) x recency, over the 370 days before. We hold all of those inputs.
  - Its docs give the recency only roughly, but the API returns each result's multiplier. From 80 of them (2026-12-26):
    recency = 1 / (1 + exp((days - 182.35) / 36.5491624)) + 0.006765, where days is the event's age at the newest event
    counted. It fits 72 to 10 decimals. Seven at whole-day ages fit 182.5 and 36.5 instead, with 1 at day 0, and one is
    0.001 off. That's the site's decay, not a published official one.
  - Checked on 2026-12-26 with about 30 requests, against our official snapshot of 2026-11-17, NA and EU in both modes,
    players matched by name (573): the median gap is 0 to 1 places down to 100th, and 2 to 9 places from 101st to 200th.
    How close it is for older dates can't be checked, because no official list from then is at hand.
  - The Brawlhalla Midseason Championship of June 2022 (1v1 and 2v2, invitational) gave no ranking points (the user,
    2026-12-26). The site counts it at x1.5, so its estimates from 2022-06-10 to mid-June 2023 are off until its
    developer fixes that, as he told the user he will. Leave the event out of our own calculation.
  - The BCX 2021 Last Chance Qualifiers shouldn't count either (the user, 2026-12-26): the best players had already
    qualified, so couldn't play. The site counts them, at x2. The SteelSeries Invitational 2022 probably didn't count (the
    user thinks so). The 2020 Last Chance Qualifiers probably didn't either (the user). Not known: Parsec and Mammoth
    Invitational 2021, and Mammoth Arcadian 2021.
  - Without the Midseason, the SteelSeries and the 2021 qualifiers, its API puts diddy at 187th, not 202nd, in EU 1v1 at
    the Summer Championship 2022. Its rankings take a list of events (`eventIds`), so any such change can be tried there.
  - It estimates diddy at 196th to 206th in EU 1v1 from July to November 2022. Its players carry our player_id
    (`bmg_esports_id`).
- "Was 129th enough to get a pr" takes the ranking's 129th place for a tournament's.
- "Which player has the most sets won in a row" is answered with the longest runs to a win. No tool counts sets won in a
  row across events.

## Left from the capstone

- The final run's 130 drafted verdicts on the 45 questions (`eval/results/20261121-final-questions-judgments.toml`) were confirmed by the user (2026-11-22): 113 of 135 right stands as reviewed. Still open: verifying c14-c19.
- 2026-11-22: the targeted run of the additions and the Sonnet experiment are in the log. The Sonnet verdicts and the final conversations' hand count (126 of 144) were confirmed by the user (2026-11-22). Waiting on the user: a rerun of the live comparison's two phrasings (qwen3:30b, seeds 0-2, about 5 minutes); verifying c20-c24, and reviewing the targeted run's drafts (`eval/results/20261122-targeted-questions-judgments.toml`); reviewing Checkpoint 5's drafted verdicts (`eval/results/20261122-checkpoint5-*-judgments.toml`) and its two findings (the names correction's swap inside "formerly Godly", the answer check reading "SteelSeries" as a name).
- The run worktree (`C:\Users\Rayhan\esports-analyst-agent-runs`) can be removed (`git worktree remove --force`). The web app's servers share `data/rag/chroma`, so a run of a different example bank gets a store of its own (a worktree with its own `data/rag`), and a restart of the web app rebuilds its store. Time templates with the agent's x64 Python (`py -3.14`), which is slower than the ARM64 one.
- From the number check's measurement (2026-11-18), still open: the replacement's wording (the prompt's own facts count as evidence since 7f49596, the user's decision; `top=1` was settled by fix 3, as inline code), stage 2 for a query that filters on a player without selecting it (q45 seed 0), and whether q15's and q44's gains hold in another run. From the held-out set's final measurement, still not acted on: long set lists misread (h04) and h13's Pro Series finals. The user's review of the drafted verdicts (`eval/results/202611*-judgments.toml`) is still pending.
- Still open from before the templates: step 3 of the fixes, `resolve_event` leading with a cancelled or unreliable status, for `run_sql` questions; step 4's answer-check wording (q03), its worked example for a set's two players being ex29 now; step 5, an answer verifier replayed on the recorded runs first; and a `format` filter holding a mode in a COUNT, which no diagnosis catches (q44 seed 2 in step 2; h09 and h11 with retrieval off).
- For the harness: draft the retrieval-off arm's 16 runs left (q14 seed 1 is automatic since the name fix) and read its 11 unread machine verdicts.
- Still open from the 2026-10-19 to 2026-10-25 entries: the retrieval threshold; the prompt lines on `v_team_results` (only 2v2) and integer division; current names, and the minimum number of matches; how to get question 6 aggregated (with retrieval on, all 3 runs did). Then the agent's design, explained before it's built. Before eval-v2 is frozen, the high-impact merges are decided, Boomie's proposal among them.

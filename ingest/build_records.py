"""Each player's set record at each tournament (set_records), added up from the matches once they're all in and the
records of one person are merged. Added on 2026-12-26: live, "players with the most 0-2" was answered with sets lost
2-0, since nothing held a tournament's record, and adding up every set takes about 20 seconds, too long for a question.

A record covers a whole competition, every phase, under its last phase's event. Only standard 1v1 and 2v2 count: a crew
battle's sets are the crew's. A player who never played a set (a no-show) has no row."""

RECORDS = """
INSERT INTO set_records (player_id, event_id, mode, sets_won, sets_lost, free_wins, dq_losses, unknown_forfeits)
SELECT player_id, event_id, mode, won, lost, free, dq, unknown FROM (
  SELECT i.canonical_id AS player_id, v.counts_as AS mode,
         v.event_id,  -- the last phase's: SQLite takes a bare column from the row with the MAX
         MAX(COALESCE(v.phase_order, 0) * 100000000000 + COALESCE(v.start_time, 0)),
         SUM(m.is_no_contest = 0 AND m.winner_side = mp.side) AS won,
         SUM(m.is_no_contest = 0 AND m.winner_side <> mp.side) AS lost,
         SUM(m.is_no_contest = 1 AND m.reported_winner_side IS mp.side) AS free,
         SUM(m.is_no_contest = 1 AND m.reported_winner_side IS NOT NULL AND m.reported_winner_side <> mp.side) AS dq,
         SUM(m.is_no_contest = 1 AND m.reported_winner_side IS NULL) AS unknown
    FROM matches m
    JOIN match_players mp ON mp.match_id = m.match_id
    JOIN players i ON i.player_id = mp.player_id
    JOIN v_events v ON v.event_id = m.event_id
   WHERE v.counts_as IS NOT NULL AND v.format = 'standard'
   GROUP BY i.canonical_id, v.competition_key, v.counts_as)
 WHERE won + lost > 0
"""


def step(build):
    build.db.execute(RECORDS)
    rows, winless = build.db.execute("SELECT COUNT(*), SUM(sets_won = 0 AND losses = 2) FROM v_set_records").fetchone()
    build.log(f"  {rows} set records, {winless or 0} of them 0-2")

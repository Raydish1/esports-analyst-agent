import json
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "tests"))  # for the other tests' fixtures, however this module is run
import react  # noqa: E402
import templates  # noqa: E402
from test_agent import Scripted, reply  # noqa: E402
from test_views import A, A2, B, C, D, E, F, build, build_records, populate  # noqa: E402


class Fixture(unittest.TestCase):
    """The view tests' database in a file, as the tools open one, with a tie added: F shares 3rd place with C at the
    Cup. Its events: Cup (1v1) and Duos (2v2), which the alias 'cup 2020' names together; League, in two phases;
    Crew Battle 3v3; Kung Foot, a side format; Dreamland, cancelled; League Week 1, with unreliable placements."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path = Path(cls.tmp.name) / "db.sqlite"
        db = sqlite3.connect(cls.path)
        populate(db)
        db.execute("INSERT INTO placements VALUES ('e1', ?, 3, NULL, 'startgg', 't')", (F,))
        db.commit()
        db.close()
        cls.tools = react.Tools(cls.path)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def call(self, name, **arguments):
        return self.tools.call(name, arguments)

    def rows(self, out, what):
        """The rows of the table whose description starts with `what`."""
        return next(t for t in out["tables"] if t["what"].startswith(what))["rows"]


class RegistryTest(Fixture):
    def test_every_template_is_offered_to_the_model_and_called_by_name(self):
        offered = {t["function"]["name"]: t["function"] for t in react.TOOLS}
        for name, template in templates.TEMPLATES.items():
            self.assertEqual(offered[name]["description"], template.description)
            self.assertEqual(set(offered[name]["parameters"]["required"]), set(template.required))
        self.assertEqual(self.call("event_results", event="cup 2020")["template"], "event_results")
        unknown = self.call("nothing")["error"]
        self.assertTrue(unknown.startswith("there is no tool named 'nothing': the tools are resolve_player,"))
        for name in templates.TEMPLATES:
            self.assertIn(name, unknown)

    def test_arguments_a_template_cant_use_get_errors_the_model_can_act_on(self):
        self.assertEqual(self.call("event_results")["error"], "event_results needs event: event_results takes event, top")
        self.assertIn("has no argument 'mode'", self.call("event_results", event="cup 2020", mode="1v1")["error"])
        self.assertIn("top is a whole number, 1 or more", self.call("event_results", event="cup 2020", top=0)["error"])
        self.assertIn("top is a whole number", self.call("event_results", event="cup 2020", top="eight")["error"])
        self.assertEqual(len(self.rows(self.call("event_results", event="cup 2020", top="2"), "each event's top 2")), 4)

    def test_a_template_keeps_the_sql_it_ran_with_the_ids_written_in(self):
        ran = self.call("event_results", event="cup 2020")["ran"]
        self.assertEqual(len(ran), 2)
        self.assertIn("FROM v_results r JOIN players p ON p.player_id = r.player_id WHERE r.event_id IN ('e1', 'e2')"
                      " AND r.placement <= 1", ran[1])

    def test_a_list_over_the_token_budget_is_left_out_with_its_count_and_the_rest_stays(self):
        with patch.object(templates, "TOKEN_BUDGET", 120):
            out = self.call("event_results", event="cup 2020", top=3)
        listed, placements = out["tables"]
        self.assertEqual(len(listed["rows"]), 2)
        self.assertEqual((placements["row_count"], placements["complete"], "rows" in placements), (6, False, False))
        self.assertTrue(placements["note"].startswith("6 rows, too many to show with the rest"))

    def test_the_loop_traces_the_sql_and_shows_the_model_the_result_without_it(self):
        ask = Scripted(reply(calls=[("event_results", {"event": "cup 2020"})]), reply("A won the Cup."))
        trace = react.run("Who won the cup in 2020?", self.tools, ask=ask, log=lambda *_: None)
        call = trace["steps"][0]["tool_calls"][0]
        self.assertEqual(len(call["ran"]), 2)
        self.assertNotIn("ran", json.loads(call["observation"]))
        self.assertNotIn("ran", json.loads(ask.sent[1][-1]["content"]))
        self.assertIn("**The SQL it ran**", react.markdown([{**trace, "number": None, "seed": 0}], {
            "run": "r", "model": "m", "variant": "v", "think": True, "seeds": [0], "snapshot": {"file": "f"},
            "max_steps": 8, "ollama": "0"}))
        self.assertEqual(react.preview(call["observation"]),
                         "the events the name means: 2 rows; each event's winners, a team's players together: 2 rows")

    def test_the_answer_check_counts_the_players_a_template_returned_a_teams_included(self):
        shown = react.Shown(self.tools.resolver)
        out = self.call("event_results", event="cup 2020")
        del out["ran"]
        shown.observe("event_results", out)
        self.assertEqual(shown.players, {A, B})

    def test_player_ids_no_tool_returned_are_refused_until_a_template_returns_them(self):
        h2h = ("head_to_head", {"player_id": A, "opponent_id": B})
        ask = Scripted(reply(calls=[h2h]), reply(calls=[("event_results", {"event": "cup 2020"})]), reply(calls=[h2h]),
                       reply("A leads B 3-0."))
        trace = react.run("How has A done against B?", self.tools, ask=ask, log=lambda *_: None)
        refused, _, ran = (s["tool_calls"][0] for s in trace["steps"][:3])
        self.assertTrue(json.loads(refused["observation"])["error"].startswith(
            f"player_ids {A} and {B} weren't returned by any tool in this conversation"))
        self.assertNotIn("ran", refused)  # nothing was queried
        self.assertEqual(json.loads(ran["observation"])["template"], "head_to_head")  # the Cup's winners were A and B

    def test_a_template_call_is_a_new_query_after_a_result_too_large_to_show(self):
        many = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 3000) SELECT x, 'a name' FROM c"
        ask = Scripted(reply(calls=[("run_sql", {"query": many})]), reply(calls=[("event_results", {"event": "cup 2020"})]),
                       reply("A won the Cup."))
        trace = react.run("Who won the cup in 2020?", self.tools, ask=ask, log=lambda *_: None)
        self.assertEqual((trace["outcome"], trace["steps_used"]), ("answered", 3))
        self.assertFalse(any(s.get("size_check") for s in trace["steps"]))


class EventResultsTest(Fixture):
    def test_winners_come_with_a_teams_players_together_and_names_next_to_ids(self):
        out = self.call("event_results", event="cup 2020")
        self.assertEqual((out["scope"], out["event"]), ("official events", {
            "name": "cup 2020", "status": "confident", "matched": "alias 'cup 2020'"}))
        self.assertEqual(self.rows(out, "the events"), [["Cup", "e1", "1970-01-01", "1v1", None, None],
                                                        ["Duos", "e2", "1970-01-01", "2v2", None, None]])
        self.assertEqual(self.rows(out, "each event's winners"), [["Cup", "1970-01-01", "1v1", 1, "A", [A]],
                                                                  ["Duos", "1970-01-01", "2v2", 1, "A / B", [A, B]]])
        self.assertIn("The name covers both a 1v1 and a 2v2 event: answer for both, or say which one the answer is"
                      " about.", out["notes"])  # q10 and q19: qwen3:30b gave the 1v1 alone

    def test_each_event_comes_with_its_event_id_for_a_query_of_its_sets(self):
        events = next(t for t in self.call("event_results", event="cup 2020")["tables"]
                      if t["what"] == "the events the name means")
        self.assertEqual((events["columns"][:2], [row[:2] for row in events["rows"]]),
                         (["event", "event_id"], [["Cup", "e1"], ["Duos", "e2"]]))
        final = self.call("run_sql", query="SELECT winner_name, loser_name FROM v_sets_1v1 WHERE event_id ="
                                           f" '{events['rows'][0][1]}' AND winner_placement = 1 AND loser_placement = 2")
        self.assertEqual({tuple(row) for row in final["rows"]}, {("A", "B")})  # the Cup's final, found by its ID
        with patch.object(templates, "IDS_IN_SQL", 1):  # more events than resolve_event gives IDs for, as a series
            many = self.call("event_results", event="cup 2020")
        self.assertNotIn("event_id", many["tables"][0]["columns"])
        self.assertIn("For SQL on these 2 events, use resolve_event's sql condition for 'cup 2020': their IDs are too"
                      " many to list.", many["notes"])

    def test_a_cutoff_never_splits_a_tie(self):
        out = self.call("event_results", event="cup 2020", top=3)
        cup = [row[3:] for row in self.rows(out, "each event's top 3") if row[0] == "Cup"]
        self.assertEqual(cup, [[1, "A", [A]], [2, "B", [B]], [3, "C", [C]], [3, "F", [F]]])
        self.assertIn("Rows on the same placement in one event are tied there: give them the same place.", out["notes"])
        self.assertNotIn("tied", " ".join(self.call("event_results", event="cup 2020", top=2)["notes"]))

    def test_an_event_that_wasnt_held_or_has_unreliable_placements_says_so_first_and_has_no_winner(self):
        out = self.call("event_results", event="dreamland")
        self.assertTrue(out["notes"][0].startswith("Dreamland (1970-01-01) was not held, so it has no results"))
        self.assertEqual((self.rows(out, "the events")[0][4], self.rows(out, "each event's winners")), ("cancelled", []))
        out = self.call("event_results", event="league week 1")
        self.assertIn("has unreliable placements, so they aren't results and it has no reliable winner", out["notes"][0])
        self.assertEqual((self.rows(out, "the events")[0][4], self.rows(out, "each event's winners")),
                         ("placements_unreliable", []))  # C and D both "won" it: neither is listed

    def test_a_crew_is_one_row_and_a_side_format_has_no_results(self):
        out = self.call("event_results", event="crew battle")
        self.assertEqual(self.rows(out, "each event's winners"),
                         [["Crew Battle 3v3", "1970-01-01", "1v1 (crew battle)", 1, "A / B / C", [A, B, C]]])
        self.assertIn("A crew battle's placement is the crew's: a team result, which counts as 1v1.", out["notes"])
        out = self.call("event_results", event="kung foot")
        self.assertEqual(self.rows(out, "the events")[0][3], "kung foot (neither 1v1 nor 2v2)")
        self.assertEqual(self.rows(out, "each event's winners"), [])
        self.assertIn("counts as neither 1v1 nor 2v2, so its placements aren't results here", out["notes"][0])

    def test_a_name_matching_several_tournaments_gets_each_one_labelled_the_closest_first(self):
        out = self.call("event_results", event="league")
        self.assertEqual(out["event"]["status"], "ambiguous")
        self.assertTrue(out["notes"][0].startswith("'league' matches 2 tournaments, the closest name first. Say which"))
        self.assertEqual([row[0] for row in self.rows(out, "the events")][-1], "League Week 1")
        self.assertEqual(self.rows(out, "each event's winners"), [["League", "1970-01-01", "1v1", 1, "C", [C]]])
        phases = next(note for note in out["notes"] if "phases of one competition" in note)
        self.assertIn("each player's result counts once, at the last phase they reached", phases)
        self.assertFalse(any("has no placements" in note for note in out["notes"]))  # the Swiss phase isn't missing any

    def test_a_name_no_event_has_or_only_partly_gets_no_results(self):
        out = self.call("event_results", event="zzz 2031")
        self.assertEqual((out["event"], out["tables"]), ({"name": "zzz 2031", "status": "not_found"}, []))
        self.assertIn("No official event matches this name", out["notes"][0])
        out = self.call("event_results", event="dreamland finals")
        self.assertTrue(out["notes"][0].startswith("No event has all the words of 'dreamland finals'"))
        self.assertEqual([t["what"] for t in out["tables"]], ["the closest events"])
        self.assertEqual(out["ran"], [])  # nothing was queried
        with patch.object(templates, "EVENTS_AT_MOST", 1):
            out = self.call("event_results", event="cup 2020")
        self.assertIn("matches 2 events, too many to answer for", out["notes"][0])
        self.assertIn("event is the event's name", self.call("event_results", event=7)["error"])


class WindowTest(Fixture):
    def test_since_and_until_read_a_day_a_month_or_a_year_each_included(self):
        self.assertEqual([templates.day(v, "since") for v in ("2025-10-01", "2025-10", "2025", 2025)],
                         ["2025-10-01", "2025-10-01", "2025-01-01", "2025-01-01"])
        self.assertEqual([templates.day(v, "until", last=True) for v in ("2024-02", "2024", "2024-12-31")],
                         ["2024-02-29", "2024-12-31", "2024-12-31"])
        for bad in ("last year", "2025-13", "10/01/2025", True):
            with self.assertRaises(templates.Refused):
                templates.day(bad, "since")
        self.assertIn("since (1971-01-01) is after until (1970-12-31)",
                      self.call("player_results", player_id=A, since="1971", until="1970")["error"])

    def test_a_window_narrows_every_template_that_takes_a_year_and_the_scope_says_so(self):
        every = self.call("player_results", player_id=A, since="1970-01-01")  # the fixture's events are all 1970-01-01
        self.assertEqual((every["scope"], self.rows(every, "A's results")[-1][2]),
                         ("official events, 1v1 and 2v2, since 1970-01-01", 5))
        none = self.call("player_results", player_id=A, since="1971")
        self.assertEqual(self.rows(none, "A's results")[-1][2], 0)
        self.assertIn("None of A's 5 official results (3 in 1v1, 2 in 2v2) is among these", " ".join(none["notes"]))
        ranked = self.call("rank_players", by="wins", until="1969")
        self.assertEqual((ranked["scope"], ranked["tables"][0]["rows"]), ("official events, 1v1 and 2v2, until 1969-12-31", []))
        teams = self.call("team_results", player_id=A, since="1970", until="1970")
        self.assertEqual(teams["scope"], "official events, 2v2, from 1970-01-01 to 1970-12-31")

    def test_a_head_to_head_in_a_window_counts_the_sets_in_it(self):
        every = self.call("head_to_head", player_id=A, opponent_id=B)
        within = self.call("head_to_head", player_id=A, opponent_id=B, year=1970)
        self.assertEqual(self.rows(within, "A's 1v1 record")[0][4:7], self.rows(every, "A's 1v1 record")[0][4:7])
        self.assertEqual(within["scope"], f"{templates.SETS_SCOPE}, in 1970")
        later = self.call("head_to_head", player_id=A, opponent_id=B, since="1971")
        self.assertEqual(self.rows(later, "A's 1v1 record")[0][4:7], [0, 0, 0])
        self.assertIn("A and B have no counted 1v1 sets against each other at official events since 1971-01-01",
                      " ".join(later["notes"]))


class RegionTest(Fixture):
    def test_a_region_is_its_code_or_a_name_for_it_and_its_events_are_those_whose_names_name_it(self):
        events = self.tools.events
        events.events["e-na"] = {**events.events["e1"], "name": "Winter Championship - North America", "words":
                                 "winter championship north america".split()}
        events.events["e-us"] = {**events.events["e1"], "name": "US Open", "words": ["us", "open"]}
        events.terms["na"] = ["north america", "us"]
        try:
            for name in ("na", "NA", "north america", "North American"):
                self.assertEqual(events.region(name), ("na", {"e-na", "e-us"}), name)
            self.assertEqual(events.region("oce"), ("aus", set()))
            self.assertIsNone(events.region("mars"))
        finally:
            del events.events["e-na"], events.events["e-us"]

    def test_a_region_narrows_the_results_and_its_note_says_global_events_are_in_none(self):
        out = self.call("player_results", player_id=A, region="eu")  # the fixture's events name no region
        self.assertEqual((out["scope"], self.rows(out, "A's results")[-1][2]), ("official events, 1v1 and 2v2, at"
                                                                                " the events of Europe", 0))
        self.assertIn("region counts the 0 events whose names name Europe: global events, such as Worlds and the BCX"
                      " finals, are in no region. It's where the results were, not where a player is from. Say so.",
                      out["notes"])
        self.assertIn("region is one of na, eu, sa, brz, sea, aus, mena, jpn",
                      self.call("rank_players", by="wins", region="mars")["error"])
        self.assertEqual(self.call("rank_players", by="wins", region="all")["scope"], "official events, 1v1 and 2v2")


class RankPairsTest(Fixture):
    def test_opponents_are_ranked_by_the_sets_between_them_each_pair_once_with_each_ones_wins(self):
        out = self.call("rank_pairs")  # finding 28: the biggest head-to-head, which only hand-written SQL answered
        self.assertEqual(self.rows(out, "pairs of opponents, the most sets first"), [
            [1, "A", A, "B", B, 3, 3, 0], [2, "A", A, "C", C, 1, 0, 1], [2, "A", A, "D", D, 1, 1, 0],
            [2, "B", B, "C", C, 1, 1, 0], [2, "C", C, "D", D, 1, 1, 0]])
        self.assertIn("Pairs on the same rank are tied: give them the same place.", out["notes"])
        mine = self.call("rank_pairs", of="rivals", player_id=A, top=1)  # live: megD's most-played opponent
        self.assertEqual(self.rows(mine, "A's opponents"), [[1, "A", A, "B", B, 3, 3, 0]])
        met = self.call("rank_pairs", player_id=A, mode="2v2")
        self.assertEqual(self.rows(met, "A's opponents, the most meetings first"),
                         [[1, "A", A, "C", C, 1, 1, 0], [1, "A", A, "D", D, 1, 1, 0]])

    def test_teammates_are_ranked_by_their_results_together(self):
        out = self.call("rank_pairs", of="partners")
        self.assertEqual(self.rows(out, "pairs of teammates, the most events together first"),
                         [[1, "A", A, "B", B, 2, 1, 2, 2], [2, "C", C, "D", D, 1, 0, 1, 1]])
        self.assertEqual(self.rows(self.call("rank_pairs", of="teammates", by="wins", top=1), "pairs of teammates"),
                         [[1, "A", A, "B", B, 2, 1, 2, 2]])

    def test_what_it_cant_rank_is_refused_with_the_reason(self):
        refused = self.call("rank_pairs", mode="2v2")["error"]
        self.assertIn("2v2 opponents are ranked for one player only", refused)
        self.assertIn("For the most-played pairs of 2v2 teams, use run_sql on v_match_results: group each match's side"
                      " into a team", refused)
        self.assertNotIn("mode 1v1", refused)  # live, it pointed there, which ranks players, not 2v2 teams
        self.assertIn("of is 'opponents' or 'teammates'", self.call("rank_pairs", of="enemies")["error"])
        self.assertIn("teammates play 2v2 together", self.call("rank_pairs", of="teammates", mode="1v1")["error"])
        self.assertIn("opponents are ranked by the sets", self.call("rank_pairs", by="medals")["error"])
        self.assertIn("give player_id", self.call("rank_pairs", by="record")["error"])

    def test_the_opponents_side_ranks_the_other_players_records_against_the_player(self):
        out = self.call("rank_pairs", player_id=B, side="opponents", by="record")  # live: q08 and q40 asked B's side
        rows = self.rows(out, "records against B")
        self.assertEqual(out["tables"][0]["columns"], ["rank", "player", "player_id", "sets", "wins_vs_B", "losses_vs_B"])
        self.assertEqual(rows[0][1:6], ["A", A, 3, 3, 0])  # A beat B in 3 of 3: from A's side, B's column gone
        self.assertIn("each row is another player's record against B, from that player's side: wins_vs_B are their"
                      " wins against B (B's losses to them)", " ".join(out["notes"]))
        rate = self.call("rank_pairs", player_id=B, side="opponents", by="rate")  # the counting rule: 5 sets at least
        self.assertEqual(rate["tables"], [])
        self.assertIn("with at least 5 sets or meetings between them, the minimum, so the ranking is empty.",
                      rate["notes"][-2])
        self.assertEqual(rate["notes"][-1], "The most sets here is 3 (B with A): if the question sets no minimum, call"
                                            " again without min_sets.")
        self.assertEqual(self.rows(self.call("rank_pairs", player_id=B, side="opponents", by="rate", min_sets=1),
                                   "records against B")[0][-1], 1.0)
        self.assertIn("side is 'player'", self.call("rank_pairs", player_id=B, side="enemies", by="record")["error"])

    def test_one_players_opponents_by_record_the_most_wins_then_the_fewest_losses(self):
        out = self.call("rank_pairs", player_id=A, by="record")  # live, finding 34: "best record" as most sets
        self.assertEqual([r[3] for r in self.rows(out, "A's records against opponents")], ["B", "D", "C"])
        self.assertIn("with no minimum of sets: say how the answer reads 'best record', and the minimum.",
                      " ".join(out["notes"]))
        least = self.call("rank_pairs", player_id=A, by="record", min_sets=2)
        self.assertEqual([r[3] for r in self.rows(least, "A's records")], ["B"])

    def test_a_players_own_records_by_rate_take_no_minimum_the_question_doesnt_set(self):
        out = self.call("rank_pairs", player_id=A, by="rate")  # live, c19: volst's best records came back empty
        self.assertEqual([(r[3], r[-1]) for r in self.rows(out, "A's records")], [("B", 1.0), ("D", 1.0), ("C", 0.0)])
        self.assertIn("with no minimum of sets", " ".join(out["notes"]))  # B's 3-0 before D's 1-0: a tie, more sets
        empty = self.call("rank_pairs", player_id=A, by="rate", min_sets=4)
        self.assertEqual(empty["notes"][-1], "The most sets here is 3 (A with B): if the question sets no minimum, call"
                                             " again without min_sets.")


class PowerRankingsTest(Fixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        db = sqlite3.connect(cls.path)
        db.executemany("INSERT INTO pr_snapshots VALUES (?, ?, '2026-10-02', ?, ?, ?, 5, 9, 2, 1, 0, 'stats_api')",
                       [(A, "1v1", "NA", 1, 500.0), (B, "1v1", "NA", 2, 400.0), (C, "1v1", "EU", 1, 450.0),
                        (A, "2v2", "NA", 3, 300.0)])
        db.commit()
        db.close()

    def test_a_regions_top_or_every_regions_and_a_players_rankings(self):
        out = self.call("power_rankings", region="north america", top=1)
        self.assertEqual(self.rows(out, "the 1v1 Power Rankings of NA"),
                         [["NA", "1v1", 1, "A", A, 500.0, 2, 1, 0, 5, 9]])
        self.assertEqual(out["scope"], "official Power Rankings as of 2026-10-02")
        self.assertIn("not this data's counts of official results", out["notes"][-1])
        each = self.call("power_rankings", top=1)
        self.assertEqual([r[:4] for r in self.rows(each, "the 1v1 Power Rankings, each region")],
                         [["EU", "1v1", 1, "C"], ["NA", "1v1", 1, "A"]])
        mine = self.call("power_rankings", player_id=A)
        self.assertEqual([r[:3] for r in self.rows(mine, "A's Power Rankings")], [["NA", "1v1", 1], ["NA", "2v2", 3]])
        absent = self.call("power_rankings", player_id=D)["notes"]
        self.assertIn("D isn't in the Power Rankings of 2026-10-02.", absent)
        self.assertIn("ranking points fade within about a year", absent[1])  # D's results are from 1970
        self.assertIn("That says nothing about whether they were ranked earlier.", absent[1])

    def test_one_dates_rankings_say_they_hold_no_history(self):
        for arguments in ({"player_id": A}, {"player_id": D}, {"region": "na"}):
            notes = " ".join(self.call("power_rankings", **arguments)["notes"])
            self.assertIn("The data has no Power Rankings from before 2026-10-02.", notes)
            self.assertIn("open the answer with \"I can't tell from this data\": never with yes, no, never", notes)
        self.assertEqual(templates.year_before("2026-11-17"), "2025-11-17")

    def test_a_region_the_rankings_dont_have_is_refused(self):
        self.assertIn("the Power Rankings' regions are NA, EU, SA (Brazil's too), SEA and MENA",
                      self.call("power_rankings", region="oce")["error"])


class UpsetsTest(Fixture):
    """Seeds at every event with a set: A the lowest seed (4), then D (3), C (2), and B the top seed (1)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        db = sqlite3.connect(cls.path)
        events = [e for (e,) in db.execute("SELECT DISTINCT event_id FROM matches")]
        db.executemany("INSERT OR IGNORE INTO standings VALUES (?, ?, ?, ?, NULL, NULL, NULL, 9, NULL, ?, 0, 'startgg', 't')",
                       [(e, f"{e}-{pid}", str(pid), pid, seed) for e in events for pid, seed in ((A, 4), (B, 1), (C, 2), (D, 3))])
        db.commit()
        db.close()

    def test_sets_the_lower_seed_won_the_biggest_difference_first_ties_whole(self):
        out = self.call("upsets", top=1)  # the user's definition, 2026-11-21
        rows = self.rows(out, "upsets, the biggest seed difference first")
        self.assertEqual({(r[0], r[3], r[5], r[6], r[8], r[9]) for r in rows}, {(1, "A", 4, "B", 1, 3)})
        self.assertEqual(len(rows), 3)  # A beat B in three sets, all tied at a difference of 3
        self.assertIn("An upset is a set the lower seed won: the higher initial seed number at that event", out["notes"][-2])
        mine = self.call("upsets", player_id=C)  # C, seed 2, beat A (4) and D (3): no upsets
        self.assertEqual(mine["tables"], [])
        self.assertIn("2v2 upsets need an event or a player_id", self.call("upsets", mode="2v2")["error"])


class PlayerSetsTest(Fixture):
    def test_one_players_sets_from_their_side_and_the_losses_alone(self):
        out = self.call("player_sets", player_id=A)  # audit a39: whom a player lost to at an event had no tool
        self.assertEqual(self.rows(out, "A's 1v1 sets here"), [["A", 5, 4, 1]])  # 3 over B, 1 over D, 1 lost to C
        lost = self.call("player_sets", player_id=A, result="lost")
        self.assertEqual([r[2:5] for r in self.rows(lost, "A's sets lost")], [["C", C, "lost"]])
        self.assertIn("Each set is from A's side", lost["notes"][-1])
        self.assertIn("result is 'won' or 'lost'", self.call("player_sets", player_id=A, result="draws")["error"])


def add_brackets(path, events, brackets):
    """Adds official events [(ID, name, start, is_twos)] and their sets [(ID, event, side 1, side 2, score 1, score 2,
    start, group, side, round, round name)] to a test database. As the platforms give them: a score of -1 is a DQ, and
    a 0-0 forfeit names no winner."""
    db = sqlite3.connect(path)
    db.executemany("INSERT INTO events (event_id, host, tournament_name, year, start_time, is_official, is_twos,"
                   " is_online, status, fetched_at) VALUES (?, 'SGG', ?, 2021, ?, 1, ?, 0, NULL, 't')", events)
    db.executemany("INSERT INTO matches (match_id, event_id, side1_score, side2_score, reported_winner_side, start_time,"
                   " bracket_group, bracket_side, round_number, round_name, source, fetched_at)"
                   " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'startgg', 't')",
                   [(m, e, s1, s2, 1 if s1 > s2 else 2 if s2 > s1 else None, t, g, side, n, name)
                    for m, e, _, _, s1, s2, t, g, side, n, name in brackets])
    db.executemany("INSERT INTO match_players VALUES (?, ?, ?)", [(m[0], side, pid) for m in brackets
                                                                  for side, pids in ((1, m[2]), (2, m[3])) for pid in pids])
    db.commit()
    db.close()


class LosersRunsTest(Fixture):
    """Three bracketed events. Bracket Open (1v1): E loses its first set in the pool, wins 2 losers' sets there and 2
    more in the top bracket, wins the grand final 3-1 and loses the reset 2-3. Bracket Duos (2v2): C and D win the
    losers' final and lose the grand final. Bracket Cup (1v1): F wins the losers' final and both grand final sets."""

    BRACKETS = [  # (ID, event, side 1, side 2, score 1, score 2, start, group, side, round, round name)
        ("bx-w1", "bx", [A], [E], 2, 0, 1001, "p1", "winners", 1, "Winners Round 1"),
        ("bx-w2", "bx", [B], [D], 2, 1, 1002, "p1", "winners", 1, "Winners Round 1"),
        ("bx-l1", "bx", [E], [F], 2, 0, 1003, "p1", "losers", 1, "Losers Round 1"),
        ("bx-l2", "bx", [E], [D], 2, 1, 1004, "p1", "losers", 2, "Losers Round 2"),
        ("bx-wf", "bx", [A], [B], 3, 0, 2001, "t1", "winners", 1, "Winners Final"),
        ("bx-l3", "bx", [E], [C], 3, 1, 2002, "t1", "losers", 1, "Losers Semi-Final"),
        ("bx-lf", "bx", [E], [B], 3, 2, 2003, "t1", "losers", 2, "Losers Final"),
        ("bx-g1", "bx", [E], [A], 3, 1, 2004, "t1", "grand", 1, "Grand Final"),
        ("bx-g2", "bx", [A], [E], 3, 2, 2005, "t1", "grand", 2, "Grand Final Reset"),
        ("bx2-wf", "bx2", [A, B], [C, D], 3, 1, 3001, "q1", "winners", 1, "Winners Final"),
        ("bx2-lf", "bx2", [C, D], [E, F], 3, 0, 3002, "q1", "losers", 1, "Losers Final"),
        ("bx2-g1", "bx2", [A, B], [C, D], 3, 2, 3003, "q1", "grand", 1, "Grand Final"),
        ("bx3-wf", "bx3", [C], [F], 3, 0, 4001, "r1", "winners", 1, "Winners Final"),
        ("bx3-lf", "bx3", [F], [D], 3, 1, 4002, "r1", "losers", 1, "Losers Final"),
        ("bx3-g1", "bx3", [F], [C], 3, 2, 4003, "r1", "grand", 1, "Finals"),
        ("bx3-g2", "bx3", [F], [C], 3, 0, 4004, "r1", "grand", 2, "Finals")]  # a final and its reset, as on CM

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_brackets(cls.path, [("bx", "Bracket Open", 1000, 0), ("bx2", "Bracket Duos", 3000, 1),
                                ("bx3", "Bracket Cup", 4000, 0)], cls.BRACKETS)
        cls.tools = react.Tools(cls.path)  # the new events' names

    def runs(self, **arguments):
        out = self.call("losers_runs", **arguments)
        return [] if not out["tables"] else out["tables"][0]["rows"]

    def test_the_longest_runs_first_each_with_how_it_ended(self):
        rows = self.runs(top=5)
        self.assertEqual([(r[0], r[1], r[6], r[7], r[8], r[9], r[10], r[11], r[12]) for r in rows], [
            (1, "E", 4, "Losers Round 1", "Losers Final", 2, "lost the grand final reset", "A", "3-1, 2-3"),  # both phases
            (2, "C / D", 1, "Losers Final", "Losers Final", 1, "lost the grand final", "A / B", "2-3"),
            (2, "F", 1, "Losers Final", "Losers Final", 1, "won the event", "C", "3-2, 3-0")])  # tied: one rank
        self.assertEqual(rows[1][2], [C, D])  # a team on one row, with its players' IDs

    def test_ended_mode_and_player_narrow_the_runs(self):
        self.assertEqual([r[1] for r in self.runs(ended="lost_reset")], ["E"])
        self.assertEqual([r[1] for r in self.runs(ended="reset")], ["E"])  # as a model may write it
        self.assertEqual([r[1] for r in self.runs(ended="won")], ["F"])
        self.assertEqual([r[1] for r in self.runs(mode="2v2")], ["C / D"])
        self.assertEqual([r[1] for r in self.runs(player_id=E)], ["E"])
        mine = self.call("losers_runs", player_id=A2)  # A's other record: A has no runs
        self.assertEqual(mine["tables"], [])
        self.assertIn("another record of A", " ".join(mine["notes"]))
        self.assertIn("ended is one of", self.call("losers_runs", ended="draws")["error"])

    def place(self, rows):
        db = sqlite3.connect(self.path)
        db.executemany("INSERT INTO placements (event_id, player_id, placement, source, fetched_at)"
                       " VALUES (?, ?, ?, 'startgg', 't')", rows)
        db.commit()
        db.close()

    def test_a_players_last_set_at_each_event_not_the_highest_round_number(self):  # live, 2026-12-29
        self.place([("bx", A, 1), ("bx", E, 2), ("bx", D, 5), ("bx3", F, 1), ("bx3", D, 3)])
        try:
            for event, player, expected in (
                    ("bracket open", A, ("Grand Final Reset", "E", "won", 3, 2)),
                    ("bracket open", E, ("Grand Final Reset", "A", "lost", 2, 3)),
                    ("bracket open", D, ("Losers Round 2", "E", "lost", 1, 2)),
                    ("bracket cup", F, ("Finals (the reset)", "C", "won", 3, 0)),  # both sets are called Finals there
                    ("bracket cup", D, ("Losers Final", "F", "lost", 1, 3))):
                rows = self.call("last_sets", player_id=player, event=event)["tables"][0]["rows"]
                self.assertEqual([(r[4], r[5], r[7], r[8], r[9]) for r in rows], [expected], (event, player))
            self.assertEqual(self.call("last_sets", player_id=E, event="bracket open", top=1)["tables"], [])
            # a no-show isn't missing data: "no sets stored" was said of DreamHack Valencia 2023, where Boomie DQ'd
            add_brackets(self.path, [], [("bx3-dq", "bx3", [C], [B], 0, -1, None, "r1", "winners", 0, "Winners Round 1")])
            self.place([("bx3", B, 9), ("bx3", A, 9)])
            for player, said in ((B, "B was a no-show at Bracket Cup (1v1)"), (A, "The data has no sets of A's at Bracket Cup (1v1)")):
                out = self.call("last_sets", player_id=player, event="bracket cup")
                self.assertEqual(out["tables"], [])
                self.assertIn(said, " ".join(out["notes"]))
        finally:
            db = sqlite3.connect(self.path)
            db.execute("DELETE FROM placements WHERE event_id IN ('bx', 'bx3')")
            db.execute("DELETE FROM match_players WHERE match_id = 'bx3-dq'")
            db.execute("DELETE FROM matches WHERE match_id = 'bx3-dq'")
            db.commit()
            db.close()

    def test_a_query_that_takes_the_highest_round_as_the_last_set_is_refused(self):
        def ran(sql):
            return self.tools.call("run_sql", {"query": sql})
        for sql in ("SELECT MAX(b.round_number) FROM v_bracket_sets b WHERE player_id = 1",
                    "SELECT match_id FROM v_bracket_sets WHERE player_id = 1 ORDER BY start_date, round_number DESC LIMIT 1"):
            self.assertIn("call last_sets", ran(sql)["error"])
        for sql in ("SELECT bracket_group, MAX(round_number) FROM v_bracket_sets WHERE player_id = 1 GROUP BY 1",
                    "SELECT round_number FROM v_bracket_sets WHERE event_id = 'bx' ORDER BY round_number"):
            self.assertNotIn("error", ran(sql))

    def test_the_view_numbers_a_grand_final_and_its_reset_and_marks_the_last_bracket(self):
        db = sqlite3.connect(self.path)
        rows = dict(db.execute("SELECT match_id || '/' || player_id, grand_final || ',' || in_last_bracket"
                               " FROM v_bracket_sets WHERE event_id = 'bx'").fetchall())
        db.close()
        self.assertEqual((rows[f"bx-g1/{E}"], rows[f"bx-g2/{E}"]), ("1,1", "2,1"))
        self.assertIsNone(rows[f"bx-l1/{E}"])  # no grand_final: the whole text is NULL
        self.assertEqual(len(rows), 18)  # every set from both sides

    def test_the_prompt_names_the_view_and_the_template_on_a_snapshot_with_rounds(self):
        system = react.prompt(self.path, react.MAX_STEPS)
        self.assertIn("- v_bracket_sets(player_id, match_id", system)
        self.assertIn("grand final reset: losers_runs", system)
        self.assertIn("round is in v_bracket_sets, by match_id", system)
        self.assertNotIn("No round names are", system)
        self.assertIn("losers_runs", self.tools.names)


class LosersRunEndingsTest(Fixture):
    """Events shaped like those on the live build whose runs came out wrong (2026-12-21)."""

    EVENTS = [("pl", "Pools Open", 5000, 0), ("wv", "Waves Open", 6000, 0), ("ns", "No Shows Open", 8000, 0),
              ("wo", "Walkover Cup", 9000, 0), ("ff", "Forfeit Masters", 9500, 0), ("td", "Two Days Open", 7000, 0)]
    BRACKETS = [
        # Pools Open, as Combo Breaker 2017: the pool has no start times and a higher ID than the top bracket. E wins two
        # losers' sets in the pool and one in the top bracket, then loses there.
        ("pl-l1", "pl", [E], [F], 2, 0, None, "902", "losers", 1, "Losers Round 1"),
        ("pl-l2", "pl", [E], [D], 2, 1, None, "902", "losers", 2, "Losers Final"),
        ("pl-l3", "pl", [E], [C], 3, 1, 5101, "901", "losers", 1, "Losers Round 1"),
        ("pl-l4", "pl", [B], [E], 3, 0, 5102, "901", "losers", 2, "Losers Final"),
        # its final has a start time and its reset has none, as at two events; B wins the first set and loses the reset
        ("pl-g1", "pl", [B], [A], 3, 2, 5103, "901", "grand", 3, "Grand Final"),
        ("pl-g2", "pl", [B], [A], 1, 3, None, "901", "grand", 3, "Grand Final Reset"),
        # Waves Open, as the North America Mammoth Cup 2020: the next phase (803) starts before the pools' second wave
        # (802). E and F each lose there, F in a set with no start time.
        ("wv-w1", "wv", [A], [B], 2, 0, 6100, "803", "winners", 1, "Winners Round 1"),
        ("wv-l1", "wv", [F], [C], 2, 0, 6110, "801", "losers", 1, "Losers Final"),
        ("wv-l2", "wv", [E], [C], 2, 0, 6210, "802", "losers", 1, "Losers Round 1"),
        ("wv-l3", "wv", [E], [D], 2, 1, 6220, "802", "losers", 2, "Losers Final"),
        ("wv-l4", "wv", [B], [E], 2, 0, 6230, "803", "losers", 1, "Losers Round 1"),
        ("wv-l5", "wv", [B], [F], 2, 1, None, "803", "losers", 2, "Losers Round 2"),
        # neither its final nor its reset has a start time, as at five events
        ("wv-g2", "wv", [B], [A], 1, 3, None, "803", "grand", 3, "Grand Final Reset"),
        ("wv-g1", "wv", [B], [A], 3, 2, None, "803", "grand", 3, "Grand Final"),
        # Two Days Open, as CEO: Dreamland 2017 and MAX MODE 2025: each day's bracket has its own grand final, and only
        # the second day's decides the event. E loses both. The second day's only start time is on a DQ, as at CEO.
        ("td-l1", "td", [E], [D], 2, 0, 7010, "702", "losers", 1, "Losers Final"),
        ("td-g1", "td", [A], [E], 3, 1, 7020, "702", "grand", 2, "Grand Final"),
        ("td-w1", "td", [B], [F], 0, -1, 7100, "701", "winners", 1, "Winners Final"),
        ("td-l2", "td", [E], [C], 2, 0, None, "701", "losers", 1, "Losers Semi-Final"),
        ("td-l3", "td", [E], [D], 2, 1, None, "701", "losers", 2, "Losers Final"),
        ("td-g2", "td", [B], [E], 3, 2, None, "701", "grand", 3, "Grand Final"),
        # No Shows Open, on start.gg: E gets through one set by C's DQ and goes out by their own, to D
        ("ns-l1", "ns", [E], [F], 2, 0, 8010, "951", "losers", 1, "Losers Round 1"),
        ("ns-l2", "ns", [E], [C], 0, -1, 8020, "951", "losers", 2, "Losers Quarter-Final"),
        ("ns-l3", "ns", [E], [B], 2, 1, 8030, "951", "losers", 3, "Losers Semi-Final"),
        ("ns-l4", "ns", [D], [E], 0, -1, 8040, "951", "losers", 4, "Losers Final"),
        ("ns-g1", "ns", [A], [D], 3, 0, 8050, "951", "grand", 5, "Grand Final"),
        # Walkover Cup, as the Brawlhalla Autumn Championship (BRZ) 2019: A is disqualified in the grand final. D has no
        # set after a win, as two sides at BCX 2025.
        ("wo-l0", "wo", [D], [C], 2, 0, 9005, "961", "losers", 1, "Losers Round 1"),
        ("wo-l1", "wo", [F], [E], 2, 1, 9010, "961", "losers", 2, "Losers Final"),
        ("wo-g1", "wo", [A], [F], -1, 0, 9020, "961", "grand", 2, "Grand Final"),
        ("wo-g2", "wo", [A], [F], -1, 0, None, "961", "grand", 2, "Grand Final Reset"),
        # Forfeit Masters, on Challengermode, whose 0-0 forfeits name no winner: E plays on after one and not after the
        # other, and C's grand final is one.
        ("ff-l1", "ff", [E], [F], 2, 0, 9510, "971", "losers", 1, "Lower Round 1"),
        ("ff-l2", "ff", [C], [E], 0, 0, 9520, "971", "losers", 2, "Lower Round 2"),
        ("ff-l3", "ff", [E], [D], 2, 1, 9530, "971", "losers", 3, "Lower Semi finals"),
        ("ff-l4", "ff", [B], [E], 0, 0, 9540, "971", "losers", 4, "Lower Finals"),
        ("ff-l5", "ff", [C], [D], 2, 0, 9550, "972", "losers", 1, "Lower Round 1"),
        ("ff-g1", "ff", [A], [C], 0, 0, 9560, "972", "grand", 2, "Finals")]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_brackets(cls.path, cls.EVENTS, cls.BRACKETS)
        cls.tools = react.Tools(cls.path)

    def runs(self, event, players):
        """[(losers' wins, first round, last round, brackets, how it ended, against, the final's scores)]"""
        out = self.call("losers_runs", event=event, top=9)
        return [tuple(r[6:]) for r in out["tables"][0]["rows"] if r[1] == players]

    def test_a_pool_with_no_start_times_comes_before_the_bracket_with_the_grand_final(self):
        self.assertEqual(self.runs("pools open", "E"),
                         [(3, "Losers Round 1", "Losers Round 1", 2, "lost in the losers' bracket", "B", None)])

    def test_a_sides_brackets_go_by_its_own_sets_when_the_next_phase_starts_before_its_pool(self):
        self.assertEqual(self.runs("waves open", "E"),
                         [(2, "Losers Round 1", "Losers Final", 1, "lost in the losers' bracket", "B", None)])

    def test_a_loss_with_no_start_time_in_a_later_bracket_ends_the_run(self):
        self.assertEqual(self.runs("waves open", "F"),
                         [(1, "Losers Final", "Losers Final", 1, "lost in the losers' bracket", "B", None)])

    def test_a_reset_with_no_start_time_comes_after_its_final(self):
        self.assertEqual(self.runs("pools open", "B"),
                         [(1, "Losers Final", "Losers Final", 1, "lost the grand final reset", "A", "3-2, 1-3")])

    def test_only_the_last_brackets_grand_final_ends_a_run(self):
        self.assertEqual(self.runs("two days open", "E"), [
            (2, "Losers Semi-Final", "Losers Final", 1, "lost the grand final", "B", "2-3"),
            (1, "Losers Final", "Losers Final", 1, "went on to a later phase", None, None)])

    def test_a_run_goes_on_past_a_dq_the_side_got_through_and_ends_with_its_own(self):
        self.assertEqual(self.runs("no shows open", "E"),
                         [(2, "Losers Round 1", "Losers Semi-Final", 1, "went out by a DQ or a forfeit", "D", None)])

    def test_a_forfeit_with_no_winner_named_ends_a_run_only_as_the_sides_last_set(self):
        self.assertEqual(self.runs("forfeit masters", "E"),
                         [(2, "Lower Round 1", "Lower Semi finals", 1, "went out by a DQ or a forfeit", "B", None)])

    def test_a_grand_final_won_by_dq_wins_the_event(self):
        self.assertEqual(self.runs("walkover cup", "F"), [(1, "Losers Final", "Losers Final", 1, "won the event", "A",
                                                           "won by DQ or forfeit, won by DQ or forfeit")])

    def test_a_run_says_when_the_data_doesnt_show_how_it_ended(self):
        self.assertEqual(self.runs("walkover cup", "D"),
                         [(1, "Losers Round 1", "Losers Round 1", 1, "ended in a way the data doesn't show", None, None)])
        self.assertEqual(self.runs("forfeit masters", "C"),
                         [(1, "Lower Round 1", "Lower Round 1", 1, "ended in a way the data doesn't show", "A", None)])

    def view(self, column, event):
        """{match_id: the column's value in v_bracket_sets} for an event's sets"""
        db = sqlite3.connect(self.path)
        rows = dict(db.execute(f"SELECT match_id, {column} FROM v_bracket_sets WHERE event_id = ?", (event,)))
        db.close()
        return rows

    def test_the_view_numbers_a_reset_2_when_it_or_its_final_has_no_start_time(self):
        for event in ("wv", "pl"):
            numbers = self.view("grand_final", event)
            self.assertEqual((numbers[f"{event}-g1"], numbers[f"{event}-g2"]), (1, 2), event)

    def test_the_views_last_bracket_is_the_one_whose_grand_final_decided_the_event(self):
        self.assertEqual(self.view("in_last_bracket", "td"),
                         {"td-l1": 0, "td-g1": 0, "td-l2": 1, "td-l3": 1, "td-g2": 1})

    def test_ended_takes_a_dq_as_a_model_may_write_it(self):
        for word in ("disqualified", "DQ", "DQ'd", "forfeit"):
            rows = self.call("losers_runs", ended=word)["tables"][0]["rows"]
            self.assertEqual({(r[1], r[3]) for r in rows}, {("E", "No Shows Open"), ("E", "Forfeit Masters")}, word)


class RankRecordsTest(Fixture):
    """The Open (1v1), where D went 0-2, E lost two sets around an opponent's DQ, and F around a forfeit whose winner
    isn't reported; and the Pairs Open (2v2), where C and D went 0-2."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        db = sqlite3.connect(cls.path)
        db.executemany("INSERT INTO events (event_id, host, tournament_name, year, start_time, is_official, is_twos,"
                       " is_online, fetched_at) VALUES (?, 'SGG', ?, 2021, ?, 1, ?, 0, 't')",
                       [("open", "Open", 1612137600, 0), ("pairs", "Pairs Open", 1612224000, 1)])
        sets = [("open", 2, 0, 1, [A], [D]), ("open", 2, 1, 1, [B], [D]),
                ("open", 2, 0, 1, [A], [E]), ("open", 0, -1, 1, [E], [C]), ("open", 2, 0, 1, [B], [E]),
                ("open", 2, 0, 1, [A], [F]), ("open", 0, 0, None, [F], [C]), ("open", 2, 0, 1, [B], [F]),
                ("pairs", 2, 0, 1, [A, B], [C, D]), ("pairs", 2, 0, 1, [E, F], [C, D])]
        db.executemany("INSERT INTO matches (match_id, event_id, side1_score, side2_score, reported_winner_side, source,"
                       " fetched_at) VALUES (?, ?, ?, ?, ?, 'startgg', 't')", [(f"o{i}", *s[:4]) for i, s in enumerate(sets)])
        db.executemany("INSERT INTO match_players VALUES (?, ?, ?)", [
            (f"o{i}", side, p) for i, s in enumerate(sets) for side, ps in ((1, s[4]), (2, s[5])) for p in ps])
        db.execute(build_records.RECORDS)
        db.commit()
        db.close()
        cls.tools = react.Tools(cls.path)

    def test_an_opponents_dq_isnt_a_set_won_and_ties_share_a_place(self):
        tied = self.call("rank_records", record="0-2", mode="1v1", year=2021)
        self.assertEqual([r[:4] for r in self.rows(tied, "players ranked")], [[1, "D", D, 1], [1, "E", E, 1], [1, "F", F, 1]])
        self.assertIn("Players on the same rank are tied: give them the same place.", tied["notes"])
        self.assertIn("No player went 1-2 here (official events, 1v1, in 2021).",
                      self.call("rank_records", record="1-2", mode="1v1", year=2021)["notes"])

    def test_last_place_is_0_2_without_getting_through_a_round_by_a_dq(self):
        out = self.call("rank_records", record="last")
        self.assertEqual(self.rows(out, "players ranked"), [[1, "D", D, 2, 5, 1, 1], [2, "C", C, 1, 5, 0, 1]])
        self.assertEqual(self.rows(self.call("rank_records", record="last place", mode="1v1"), "players ranked"),
                         [[1, "D", D, 1, 3]])
        self.assertIn("E never finished last here (official events, 1v1).",
                      self.call("rank_records", record="last", player_id=E, mode="1v1")["notes"])

    def test_a_record_reads_as_a_model_may_write_it(self):
        for written in ("0-2", "0 2", "0 wins 2 loses", "0W-2L", "0 wins, 2 losses", "last place"):
            self.assertEqual(self.call("rank_records", record=written, top=1)["tables"][0]["rows"][0][1], "D", written)
        self.assertIn("such as '0-2'", self.call("rank_records", record="bad")["error"])
        self.assertIn("needs record", self.call("rank_records")["error"])

    def test_one_players_tournaments_with_the_record(self):
        out = self.call("rank_records", record="0-2", player_id=D)
        self.assertEqual(self.rows(out, "D's count"), [[None, "D", D, 2, 5, 1, 1]])
        self.assertEqual([r[0] for r in self.rows(out, "the tournaments")], ["Pairs Open", "Open"])
        none = self.call("rank_records", record="0-2", player_id=A2, year=2021)  # A's other record
        self.assertIn("A never went 0-2 here (official events, 1v1 and 2v2, in 2021).", none["notes"])

    def test_the_prompt_and_tool_come_only_with_the_records(self):
        self.assertIn("v_set_records", react.prompt(self.path, react.MAX_STEPS))
        with patch.object(react, "has_records", return_value=False):
            self.assertNotIn("set_records", react.prompt(self.path, react.MAX_STEPS))
            self.assertNotIn("rank_records", react.prompt(self.path, react.MAX_STEPS))
            self.assertNotIn("rank_records", react.Tools(self.path).names)


class NoShowsTest(Fixture):
    """F's one more result: 33rd at the Alpha Beta Cup's 1v1, where both of F's sets were DQs."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        db = sqlite3.connect(cls.path)
        db.execute("INSERT INTO events (event_id, host, tournament_name, year, start_time, is_official, is_twos, is_online,"
                   " fetched_at) VALUES ('absent', 'SGG', 'Absent Open', 2021, 1612137600, 1, 0, 0, 't')")
        db.execute("INSERT INTO placements VALUES ('absent', ?, 33, NULL, 'startgg', 't')", (F,))
        db.executemany("INSERT INTO matches (match_id, event_id, side1_score, side2_score, reported_winner_side, source,"
                       " fetched_at) VALUES (?, 'absent', -1, 0, 2, 'startgg', 't')", [("n1",), ("n2",)])
        db.executemany("INSERT INTO match_players VALUES (?, ?, ?)", [("n1", 1, F), ("n1", 2, B), ("n2", 1, F), ("n2", 2, C)])
        db.execute("INSERT INTO events (event_id, host, tournament_name, year, start_time, is_official, is_twos, is_online,"
                   " fetched_at) VALUES ('left', 'SGG', 'Early Exit', 2021, 1612224000, 1, 0, 0, 't')")
        db.executemany("INSERT INTO placements VALUES ('left', ?, ?, NULL, 'startgg', 't')", [(D, 17), (E, 9), (C, 25)])
        sets = [("l1", 2, 0, 1, 10, D, E), ("l2", -1, 0, 2, 20, D, B),  # D wins, then is DQ'd
                ("l3", -1, 0, 2, 5, E, B), ("l4", 0, 2, 2, 30, E, B),  # E is DQ'd first, then plays on
                ("l5", 0, 0, None, 40, C, B)]  # a forfeit with no winner reported
        db.executemany("INSERT INTO matches (match_id, event_id, side1_score, side2_score, reported_winner_side, start_time,"
                       " source, fetched_at) VALUES (?, 'left', ?, ?, ?, ?, 'startgg', 't')", [s[:5] for s in sets])
        db.executemany("INSERT INTO match_players VALUES (?, ?, ?)",
                       [(s[0], side, p) for s in sets for side, p in ((1, s[5]), (2, s[6]))])
        db.commit()
        db.close()
        cls.tools = react.Tools(cls.path)

    def test_a_players_no_shows_are_marked_and_played_only_leaves_them_out(self):
        out = self.call("player_results", player_id=F, mode="1v1")
        tally = next(t for t in out["tables"] if t["what"].startswith("how many times"))
        self.assertEqual((tally["columns"][-1], tally["rows"][-1]), ("no_shows", ["1v1", 33, 1, 1]))
        said = " ".join(out["notes"])  # over a whole record, no count to repeat: live, "boomie stats" ended on it
        self.assertIn("The no_shows column marks the placements given without playing a set", said)
        self.assertNotIn("1 no-show", said)
        self.assertIn(templates.ONLY_IF_ASKED, " ".join(out["notes"]))  # a general profile leaves them out (2026-12-30)
        for word in (True, "true"):
            played = self.call("player_results", player_id=F, mode="1v1", played_only=word)
            self.assertNotIn(33, [r[1] for r in self.rows(played, "how many times")])
            self.assertTrue(any(n.startswith("Left out: 1 no-show") for n in played["notes"]))
        self.assertIn("true or false", self.call("player_results", player_id=F, played_only="maybe")["error"])

    def test_a_dq_after_playing_is_marked_and_isnt_a_no_show(self):
        out = self.call("player_results", player_id=D, event="Early Exit")
        tally = next(t for t in out["tables"] if t["what"].startswith("how many times"))
        self.assertEqual((tally["columns"][-1], tally["rows"]), ("dqd_after_playing", [["1v1", 17, 1, 1]]))
        self.assertTrue(any("D played at Early Exit (1v1), and was then DQ'd" in n for n in out["notes"]), out["notes"])
        played = self.call("player_results", player_id=D, event="Early Exit", played_only=True)
        self.assertEqual(self.rows(played, "how many times"), [["1v1", 17, 1, 1]])  # D played there: it stays

    def test_an_event_a_player_didnt_dq_from_says_so_where_the_data_can_tell(self):
        said = "E didn't DQ from this event: their last set there wasn't a DQ they lost."
        self.assertIn(said, self.call("player_results", player_id=E, event="Early Exit")["notes"])
        self.assertFalse([n for n in self.call("player_results", player_id=C, event="Early Exit")["notes"] if "didn't DQ" in n])

    def test_a_no_to_a_dq_goes_back_once_for_player_results(self):
        looked_up, said = reply(calls=[("resolve_player", {"name": "E"})]), "E did not DQ at Early Exit."
        call = reply(calls=[("player_results", {"player_id": E, "event": "Early Exit"})])
        trace = react.run(f"did player {E} dq at early exit", self.tools, ask=Scripted(looked_up, reply(said), call, reply(said)),
                          log=lambda *_: None)
        sent = trace["steps"][1]["claim_check"]
        self.assertEqual((sent["claims"], sent["action"]), ([["no_dq", "did not DQ"]], "sent back"))
        self.assertIn("only player_results can show that", sent["message"])
        self.assertEqual((trace["answer"], trace["steps_used"]), (said, 4))  # the lookup backs it, so it stands
        trace = react.run(f"did player {E} dq at early exit", self.tools, ask=Scripted(looked_up, reply(said), reply(said)),
                          log=lambda *_: None)
        self.assertNotIn("did not DQ", trace["answer"])  # said again with no lookup, it's left out

    def test_a_player_with_no_no_shows_gets_no_column(self):
        self.assertFalse([t for t in self.call("player_results", player_id=A)["tables"] if "no_shows" in t["columns"]])


class SpansAndRegionsTest(Fixture):
    """F's three more 1v1 results: 1st in North America in 2019, 2nd in Europe in 2021, 3rd at an Australian final in 2025."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        db = sqlite3.connect(cls.path)
        for event, name, year, start, placement in (("r-na", "Winter Championship - North America", 2019, 1546300800, 1),
                                                    ("r-eu", "Winter Championship - Europe", 2021, 1609459200, 2),
                                                    ("r-aus", "Australia - Final", 2025, 1735689600, 3)):
            db.execute("INSERT INTO events (event_id, host, tournament_name, year, start_time, is_official, is_twos, is_online,"
                       " fetched_at) VALUES (?, 'SGG', ?, ?, ?, 1, 0, 0, 't')", (event, name, year, start))
            db.execute("INSERT INTO placements VALUES (?, ?, ?, NULL, 'startgg', 't')", (event, F, placement))
        db.commit()
        db.close()
        cls.tools = react.Tools(cls.path)

    def test_a_span_runs_from_the_first_to_the_latest_result_with_its_count_and_longest_gap(self):
        top = self.rows(self.call("longest_spans", since="1971"), "players ranked by the time")[0]
        self.assertEqual(top, [1, "F", F, 6.0, "2019-01-01", "2025-01-01", 3, 4.0])
        self.assertEqual(self.rows(self.call("longest_spans", region="na, eu"), "players ranked")[0][3:],
                         [2.0, "2019-01-01", "2021-01-01", 2, 2.0])
        one = self.call("longest_spans", player_id=F, by="medals", min_results=3, since="1971")
        self.assertEqual(self.rows(one, "F's span")[0][:4], [None, "F", F, 6.0])
        self.assertIn("Only players with 3 or more are ranked", " ".join(one["notes"]))

    def test_one_result_is_no_span(self):
        out = self.call("longest_spans", player_id=F, by="wins")
        self.assertEqual((out["tables"], out["notes"][-1]),
                         ([], "F has fewer than 2 wins (1st places) on different days here (official events, 1v1 and 2v2)."))

    def test_several_regions_narrow_a_call_together(self):
        for written in ("na, eu", "NA and EU", "north america/europe", ["na", "eu"]):
            out = self.call("player_results", player_id=F, region=written)
            self.assertEqual([r[1] for r in self.rows(out, "each of them")],
                             ["Winter Championship - North America", "Winter Championship - Europe"], written)
        self.assertIn("at the events of North America and Europe", out["scope"])
        self.assertIn("several with commas between them, not 'na, mars'",
                      self.call("player_results", player_id=F, region="na, mars")["error"])

    def test_a_query_reads_an_events_region_and_cant_guess_it_from_letters_in_its_name(self):
        ran = lambda sql: self.tools.call("run_sql", {"query": sql})
        self.assertEqual(ran("SELECT event_id FROM v_event_regions WHERE region IN ('NA', 'eu') ORDER BY 1")["rows"],
                         [["r-eu"], ["r-na"]])
        self.assertEqual(ran("SELECT region FROM v_event_regions WHERE event_id = 'e1'")["rows"], [[None]])
        for guess in ("tournament_name LIKE '%NA%'", "e.event_name like '%(EU)%'", "tournament_name NOT LIKE '%North America%'"):
            self.assertIn("v_event_regions has every event's region", ran(f"SELECT 1 FROM v_events e WHERE {guess}")["error"])
        self.assertNotIn("error", ran("SELECT 1 FROM v_events WHERE tournament_name LIKE '%Winter%'"))


class NoRoundsTest(unittest.TestCase):
    """A snapshot built before rounds were kept, as eval-v1 was: no v_bracket_sets, no losers_runs, and the prompt as
    it was measured."""

    class Text:
        def __init__(self, text):
            self.text = text

        def read_text(self, encoding=None):
            return self.text

    def test_a_snapshot_without_rounds_gets_no_bracket_view_tool_or_prompt_lines(self):
        import tools as tool_module
        schema = re.sub(r"\n *(bracket_group|bracket_side|round_number|round_name) [^\n]*", "",
                        build.SCHEMA.read_text(encoding="utf-8"))
        views = "\n\n".join(v for name, v in tool_module.view_definitions().items() if name != "v_bracket_sets")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.sqlite"
            db = sqlite3.connect(path)
            with patch.object(build, "SCHEMA", self.Text(schema)), patch.object(build, "VIEWS", self.Text(views)):
                populate(db)
            db.commit()
            db.close()
            self.assertFalse(tool_module.has_rounds(path))
            db = tool_module.connect(path, 5)
            temp = {n for (n,) in db.execute("SELECT name FROM sqlite_temp_master")}
            db.close()
            self.assertNotIn("v_bracket_sets", temp)  # created, unreadable, dropped
            old = react.Tools(path)
            self.assertNotIn("losers_runs", old.names)
            self.assertNotIn("last_sets", old.names)
            self.assertIn("no tool named 'losers_runs'", old.call("losers_runs", {})["error"])
            system = react.prompt(path, react.MAX_STEPS)
            self.assertIn("No round names are\n  stored", system)
            self.assertNotIn("v_bracket_sets", system)
            self.assertNotIn("losers_runs", system)


class WinChainTest(Fixture):
    def test_the_shortest_chain_of_wins_with_each_wins_own_set(self):
        out = self.call("win_chain", player_id=A, target_id=C)  # A beat B at the Cup and the League, B beat C at the Cup
        self.assertEqual([r[1:8] + r[9:] for r in self.rows(out, "the shortest chains")],
                         [[1, "A", A, "B", B, 3, "Cup", "3-0"], [2, "B", B, "C", C, 1, "Cup", "2-0"]])
        self.assertIn("A is 2 wins away from C", out["notes"][0])
        self.assertIn("So A is 1 win away from someone who has beaten C", out["notes"][0])

    def test_a_loss_is_never_a_link(self):
        out = self.call("win_chain", player_id=C, target_id=B)  # C lost to B, but beat A, who beat B
        self.assertEqual([(r[2], r[4]) for r in self.rows(out, "the shortest chains")], [("C", "A"), ("A", "B")])
        none = self.call("win_chain", player_id=D, target_id=A)  # D never won a 1v1 set
        self.assertEqual(none["tables"], [])
        self.assertIn("No chain of 1v1 wins leads from D to A", none["notes"][0])

    def test_a_direct_win_and_a_narrowed_chain(self):
        self.assertIn("A has beaten B directly", self.call("win_chain", player_id=A, target_id=B)["notes"][0])
        self.assertIn("No chain", self.call("win_chain", player_id=C, target_id=B, event="the cup")["notes"][-1])
        self.assertIn("are both A", self.call("win_chain", player_id=A, target_id=A2)["error"])

    def test_a_long_chain_joins_the_searches_from_both_ends_and_counts_every_chain_as_short(self):
        wins = {1: {2, 3}, 2: {4}, 3: {4, 9}, 4: {5}, 5: {6}, 9: {8}, 7: {6}}

        def beaten(_query, players, _within, back=False):
            found = {}
            for a, others in wins.items():
                for b in others:
                    one, other = (b, a) if back else (a, b)
                    if one in players:
                        found.setdefault(one, set()).add(other)
            return found
        with patch.object(templates, "beaten", beaten):
            self.assertEqual(templates.shortest_chains(None, 1, 6, ""), [[1, 2, 4, 5, 6], [1, 3, 4, 5, 6]])
            self.assertEqual(templates.shortest_chains(None, 6, 1, ""), [])

    def test_it_is_offered_only_past_eval_v1(self):
        self.assertTrue(templates.TEMPLATES["win_chain"].needs_records)
        self.assertIn("win_chain", react.prompt(self.path, 8))


class NotableWinsTest(Fixture):
    def test_opponents_beaten_rank_by_their_own_record_in_each_mode(self):
        out = self.call("notable_wins", player_id=A)
        singles, doubles = self.rows(out, "the best players A has beaten in 1v1"), self.rows(out, "the best players A has beaten in 2v2")
        self.assertEqual([(r[1], r[6], r[7]) for r in singles], [(B, 3, 0), (D, 1, 0)])  # not C, whom A never beat
        db = sqlite3.connect(self.path)
        for r in singles + doubles:  # the opponent's whole record, never multiplied by the sets
            self.assertEqual(tuple(r[2:6]), db.execute(
                "SELECT SUM(placement = 1), SUM(placement <= 3), SUM(placement <= 8), MIN(placement) FROM v_results"
                " WHERE player_id = ?", (r[1],)).fetchone())
        db.close()
        self.assertEqual([(r[1], *r[10:]) for r in doubles], [(C, "3-2", "C / D", "B"), (D, "3-2", "C / D", "B")])
        self.assertIn("ranked by their official wins, then medals, then top 8s", " ".join(out["notes"]))

    def test_a_mode_with_no_win_says_so(self):
        out = self.call("notable_wins", player_id=C, top=1)
        self.assertEqual([r[1] for r in self.rows(out, "the best players C has beaten in 1v1")], [A])
        self.assertEqual(len(out["tables"]), 1)
        self.assertIn("C has no 2v2 set won here.", out["notes"])


class DominantWinsTest(Fixture):
    def test_wins_by_the_dominance_rule_and_the_flawless_ones(self):
        rows = self.rows(self.call("dominant_wins", top=10), "official wins, the most dominant first")  # audit a35
        scored, unscored = [r for r in rows if r[10] == 0], [r for r in rows if r[10] > 0]
        self.assertEqual(rows, scored + unscored)  # a run with an unscored set after every fully scored one
        self.assertEqual([r[9] for r in scored], sorted(r[9] for r in scored))  # the fewest games lost first
        flawless = self.call("dominant_wins", flawless=True)
        self.assertTrue(all(r[9] == 0 and r[10] == 0 for t in flawless["tables"] for r in t.get("rows", [])))
        self.assertIn("without a dropped game", " ".join(flawless["notes"]))

    def test_the_runs_are_v_win_runs_ranked_by_the_rule_each_win_once(self):  # in two queries: the view took over 30 s
        db = sqlite3.connect(self.path)
        expected = db.execute(  # a 2v2 win's partners are one row: one per competition
            "SELECT RANK() OVER (ORDER BY MIN(sets_played) = 0, MIN(unscored_sets) > 0, MIN(games_lost), MIN(sets_dropped),"
            " MIN(games_won) DESC), group_concat(player_id), MIN(start_date), MIN(mode), MIN(sets_played),"
            " MIN(sets_dropped), MIN(games_won), MIN(games_lost), MIN(unscored_sets) FROM v_win_runs"
            " WHERE is_crew_battle = 0 GROUP BY competition_key").fetchall()
        db.close()
        rows = self.rows(self.call("dominant_wins", top=99), "official wins, the most dominant first")
        ids = lambda v: sorted(v if isinstance(v, list) else [v])  # noqa: E731
        self.assertEqual(sorted([r[0], ids(r[2]), *r[4:]] for r in rows),
                         sorted([e[0], sorted(int(i) for i in e[1].split(",")), *e[2:]] for e in expected))

    def test_the_longest_runs_to_a_win_by_every_set_played_a_team_on_one_row(self):  # live, 2026-12-21
        db = sqlite3.connect(self.path)
        longest = sorted((s for (s,) in db.execute("SELECT MIN(sets_played) FROM v_win_runs WHERE is_crew_battle = 0"
                                                    " GROUP BY competition_key")), reverse=True)
        db.close()
        out = self.call("dominant_wins", top=99, by="sets")
        rows = self.rows(out, "official wins, the longest runs first")
        self.assertEqual([r[6] for r in rows], longest)  # the most sets first, each win once
        self.assertEqual([r[0] for r in rows], [1 + [x[6] for x in rows].index(r[6]) for r in rows])  # ties share a rank
        self.assertEqual(next((r[1], r[2]) for r in rows if r[5] == "2v2"), ("A / B", [A, B]))
        self.assertIn("every phase and both brackets counted", " ".join(out["notes"]))
        self.assertEqual(self.call("dominant_wins", top=99, by="longest")["tables"], out["tables"])  # as a model may say it
        self.assertIn("by is 'dominance' or 'sets'", self.call("dominant_wins", by="games")["error"])


class UnscoredTeamWinTest(Fixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_brackets(cls.path, [("ud", "Unscored Duos", 5000, 1)], [  # as CEO 2019's 2v2: one set of the winners' has no score
            ("ud-1", "ud", [D, C], [A, B], 3, 0, 5001, "u1", "winners", 1, "Winners Final"),
            ("ud-2", "ud", [D, C], [E, F], 3, 0, 5002, "u1", "grand", 2, "Grand Final")])
        db = sqlite3.connect(cls.path)
        db.execute("UPDATE matches SET side1_score = NULL, side2_score = NULL WHERE match_id = 'ud-2'")
        db.executemany("INSERT INTO placements VALUES ('ud', ?, ?, ?, 'startgg', 't')",
                       [(D, 1, 2), (C, 1, 2), (A, 2, 1), (B, 2, 1)])
        db.commit()
        db.close()

    def test_a_2v2_win_with_an_unscored_set_is_credited_to_both_partners(self):
        out = self.call("dominant_wins", mode="2v2", top=1)
        self.assertEqual([r[1] for r in self.rows(out, "official wins")], ["A / B"])  # the scored win ranks first
        self.assertIn("would rank near the top: C / D, Unscored Duos. Say so in one line.", " ".join(out["notes"]))


class PlayerResultsTest(Fixture):
    def test_results_are_counted_by_mode_with_the_first_the_latest_and_the_list(self):
        out = self.call("player_results", player_id=A)
        self.assertEqual((out["player"], out["scope"]), ({"player_id": A, "name": "A"}, "official events, 1v1 and 2v2"))
        self.assertEqual(self.rows(out, "A's results, counted by mode"), [  # medals counted, not left to add up
            ["A", "1v1", 3, 2, 1, 0, 3, 3, 1], ["A", "2v2", 2, 1, 0, 1, 2, 2, 1], ["A", "1v1 and 2v2", 5, 3, 1, 1, 5, 5, 1]])
        self.assertEqual(self.rows(out, "the first and the latest"), [
            ["first", "1v1", "1970-01-01", "Cup", 1], ["latest", "1v1", "1970-01-01", "Crew Battle 3v3", 1],
            ["first", "2v2", "1970-01-01", "Duos", 1], ["latest", "2v2", "1970-01-01", "Duos 2", 3]])
        self.assertEqual(self.rows(out, "each of them, oldest first"), [
            ["1970-01-01", "Cup", "1v1", 1], ["1970-01-01", "Duos", "2v2", 1], ["1970-01-01", "Duos 2", "2v2", 3],
            ["1970-01-01", "League", "1v1", 2], ["1970-01-01", "Crew Battle 3v3", "1v1 (crew battle)", 1]])
        self.assertEqual(out["notes"], ["1 of the 1v1 results is a crew battle: a team result, counted as 1v1."])
        self.assertEqual(len(out["ran"]), 5)  # the no-shows, the counts, the list, the last sets and the whole record's size
        self.assertIn(f"WHERE r.player_id = {A} GROUP BY r.mode", out["ran"][1])

    def test_the_whole_record_counts_each_placement_and_lists_where_the_best_was(self):
        out = self.call("player_results", player_id=A)  # live, placement counts made up from the list (finding 27)
        self.assertEqual(self.rows(out, "how many times each placement happened"),
                         [["1v1", 1, 2], ["1v1", 2, 1], ["2v2", 1, 1], ["2v2", 3, 1]])
        self.assertEqual(self.rows(out, "the results at the best placement"), [  # finding 26: the best, and where
            ["1v1", 1, "1970-01-01", "Crew Battle 3v3"], ["1v1", 1, "1970-01-01", "Cup"], ["2v2", 1, "1970-01-01", "Duos"]])
        with patch.object(templates, "BEST_LISTED", 1):
            capped = self.call("player_results", player_id=A)
        self.assertEqual(len(self.rows(capped, "the results at the best placement")), 2)
        self.assertIn("A placed 1st 2 times in 1v1: the latest 1 are listed at the best placement.", capped["notes"])
        narrowed = self.call("player_results", player_id=A, top=8)
        self.assertFalse(any(t["what"].startswith(("how many times", "the results at the best")) for t in narrowed["tables"]))

    def test_top_mode_year_and_event_narrow_the_results_and_the_scope_says_so(self):
        wins = self.call("player_results", player_id=A, top=1, mode="doubles")
        self.assertEqual((wins["scope"], self.rows(wins, "A's wins (1st places)")),
                         ("official events, 2v2", [["A", "2v2", 1]]))
        self.assertEqual(self.rows(wins, "the first and the latest"), [["only", "2v2", "1970-01-01", "Duos", 1]])
        year = self.call("player_results", player_id=A, year=1970)
        self.assertEqual((year["scope"], self.rows(year, "A's results")[-1][2]), ("official events, 1v1 and 2v2, in 1970", 5))
        cup = self.call("player_results", player_id=A, event="cup 2020")
        self.assertEqual((cup["scope"], cup["event"]["status"]),
                         ("official events, 1v1 and 2v2, at the 2 events the name means", "confident"))
        self.assertEqual([row[1] for row in self.rows(cup, "each of them")], ["Cup", "Duos"])

    def test_a_cutoff_leaves_out_the_counts_it_fixes(self):
        def summary(top):
            out = self.call("player_results", player_id=A, **({} if top is None else {"top": top}))
            return next(t for t in out["tables"] if t["what"].endswith("counted by mode"))
        every = ["first", "second", "third", "medals", "top8", "best"]  # the web app's cards read these by name
        for top, columns in ((1, ["player", "mode", "wins"]),  # live, a 0 under 'results' read as no 2v2 results
                             (2, ["player", "mode", "top2s", "first", "second", "best"]),
                             (3, ["player", "mode", "medals", "first", "second", "third", "best"]),
                             (8, ["player", "mode", "top8s", "first", "second", "third", "medals", "best"]),
                             (9, ["player", "mode", "top9s", *every]), (None, ["player", "mode", "results", *every])):
            self.assertEqual(summary(top)["columns"], columns, top)
        self.assertEqual(summary(3)["rows"], [["A", "1v1", 3, 2, 1, 0, 1], ["A", "2v2", 2, 1, 0, 1, 1],
                                              ["A", "1v1 and 2v2", 5, 3, 1, 1, 1]])

    def test_the_model_reads_that_a_cutoff_counts_only_its_results_and_a_ranking_takes_no_condition(self):
        self.assertTrue(templates.TEMPLATES["player_results"].description.endswith(
            "With top, it counts only those results, not the player's whole record."))
        self.assertTrue(templates.TEMPLATES["rank_players"].description.endswith("Any other condition: use run_sql."))
        self.assertIn("  - who has the most wins, medals or top 8s, or the most among players who never won (never_won):"
                      " rank_players\n", react.SYSTEM)

    def test_never_won_leaves_out_every_player_who_won(self):
        out = self.call("rank_players", by="top8s", never_won="any", top=10)  # audit kind 7: rank_players had no condition
        names = [r[1] for r in self.rows(out, "players ranked by top 8s")]
        winners = {r[1] for r in self.rows(self.call("rank_players", by="wins", top=10), "players ranked by wins")}
        self.assertFalse(set(names) & winners)
        self.assertIn("players who never won an official event", out["scope"])
        cup = self.call("rank_players", by="top8s", never_won="cup 2020", top=10)
        self.assertIn("players who never won at the events 'cup 2020' means", cup["scope"])

    def test_a_narrowed_count_says_how_many_results_the_player_has_in_all(self):
        top8 = self.call("player_results", player_id=A, top=8)  # live, volst's 25 2v2 results read as none
        self.assertIn("A has 5 official results in all (3 in 1v1, 2 in 2v2): the counts here are only the top 8s (placed"
                      " 8th or better).", top8["notes"])
        doubles = self.call("player_results", player_id=A, top=1, mode="2v2")
        self.assertIn("the counts here are only the wins (1st places) in 2v2.", doubles["notes"][-1])
        self.assertFalse(any("in all" in n for n in self.call("player_results", player_id=A)["notes"]))  # nothing left out

    def test_all_any_or_empty_asks_for_no_filter(self):
        out = self.call("player_results", player_id=A, event="all", mode="", top=8)  # live: volst's top 8 vanished
        self.assertEqual((out["scope"], "event" in out), ("official events, 1v1 and 2v2", False))
        self.assertEqual(self.rows(out, "A's top 8s")[-1][2], 5)
        self.assertEqual(self.call("player_results", player_id=A, mode="1v1 and 2v2", year="all")["scope"],
                         "official events, 1v1 and 2v2")

    def test_a_count_of_zero_says_what_it_is_zero_of(self):
        out = self.call("player_results", player_id=D, top=1)
        self.assertEqual(self.rows(out, "D's wins"), [["D", "1v1", 0], ["D", "2v2", 0], ["D", "1v1 and 2v2", 0]])
        self.assertEqual(out["notes"], ["None of D's 2 official results (1 in 1v1, 1 in 2v2) is among these: the count is"
                                        " 0, which isn't the same as never having played."])
        self.assertEqual(len(out["tables"]), 1)  # nothing first or latest, and no list
        self.assertEqual(self.call("player_results", player_id=E)["notes"],
                         ["E has no official 1v1 or 2v2 results in the data."])
        self.assertEqual(self.rows(self.call("player_results", player_id=A, year=2026), "A's results")[-1][2], 0)

    def test_an_event_name_must_be_one_tournament_and_its_status_comes_with_the_results(self):
        out = self.call("player_results", player_id=A, event="league")
        self.assertTrue(out["notes"][0].endswith("Call again with one tournament's name, as listed here."))
        self.assertEqual(([t["what"] for t in out["tables"]], out["ran"]), (["the closest events"], []))
        out = self.call("player_results", player_id=C, event="league week 1")
        self.assertIn("has unreliable placements", out["notes"][0])
        self.assertIn("the count is 0", out["notes"][1])  # C "won" it, but its placements aren't results

    def test_a_player_is_given_by_id_and_a_merged_record_is_the_person(self):
        out = self.call("player_results", player_id=A2)
        self.assertEqual(out["player"], {"player_id": A, "name": "A"})
        self.assertIn(f"player_id {A2} is another record of A (player_id {A}): these are the person's.", out["notes"])
        self.assertEqual(self.call("player_results", player_id=str(A))["player"]["player_id"], A)  # a number as text
        self.assertIn("not a name: call resolve_player with 'Raydish' first", self.call("player_results", player_id="Raydish")["error"])
        self.assertIn("no player has player_id 999", self.call("player_results", player_id=999)["error"])
        self.assertEqual(self.call("player_results", player_id=A, mode="standard")["error"], "mode is '1v1' or '2v2', not 'standard'")
        self.assertIn("top is a whole number, 1 or more", self.call("player_results", player_id=A, top=0)["error"])


class TeamHeadToHeadTest(Fixture):
    def test_one_teams_2v2_record_against_another_with_each_set(self):  # live: "raydish and megd vs moni and
        # animefan1266" got a 1v1 head-to-head, or "they never met"
        out = self.call("team_head_to_head", player_id=A, partner_id=B, opponent_id=C, opponent_partner_id=D)
        self.assertEqual(self.rows(out, "A and B's 2v2 record against C and D"),
                         [["A and B", [A, B], "C and D", [C, D], 1, 0, 1, 3, 2, 0]])
        self.assertEqual(self.rows(out, "each 2v2 set between them"), [["Duos", "1970-01-01", "A and B", 3, 2]])
        self.assertEqual(out["notes"], ["In 2v2, A and B won 1 and lost 0 of their 1 set against C and D; C and D won 0"
                                        " and lost 1."])
        self.assertEqual((out["partner"], out["opponent_partner"]), ({"player_id": B, "name": "B"},
                                                                     {"player_id": D, "name": "D"}))

    def test_an_opponent_with_any_partner_names_the_partner_and_teams_that_never_met_say_so(self):
        out = self.call("team_head_to_head", player_id=A2, partner_id=B, opponent_id=C)  # A2 is a record of A
        self.assertEqual(self.rows(out, "each 2v2 set between them"), [["Duos", "1970-01-01", "A and B", 3, 2, "D", D]])
        self.assertIn("player_id 5 is another record of A (player_id 1): these are the person's.", out["notes"])
        apart = self.call("team_head_to_head", player_id=A, partner_id=C, opponent_id=B, opponent_partner_id=D)
        self.assertEqual(self.rows(apart, "A and C's 2v2 record"), [["A and C", [A, C], "B and D", [B, D], 0, 0, 0, None,
                                                                      None, 0]])
        self.assertIn("A and C never met B and D at official events", apart["notes"][0])
        self.assertIn("four different players", self.call("team_head_to_head", player_id=A, partner_id=A,
                                                          opponent_id=C)["error"])

    def test_rank_pairs_with_a_partner_ranks_the_teams_the_duo_faced(self):
        out = self.call("rank_pairs", player_id=A, partner_id=B)
        self.assertEqual(self.rows(out, "the teams A and B faced"), [[1, "C and D", [C, D], 1, 1, 0]])
        self.assertIn("with A and B's wins against it (team_wins)", " ".join(out["notes"]))
        self.assertIn("a team plays 2v2", self.call("rank_pairs", player_id=A, partner_id=B, mode="1v1")["error"])
        self.assertIn("partner_id needs player_id", self.call("rank_pairs", partner_id=B)["error"])
        self.assertIn("leave partner_id out", self.call("rank_pairs", player_id=A, partner_id=B, of="teammates")["error"])


class TeamResultsTest(Fixture):
    def test_2v2_is_its_one_mode(self):
        self.assertEqual(self.call("team_results", player_id=A, partner_id=B, mode="2v2"),
                         self.call("team_results", player_id=A, partner_id=B))
        self.assertIn("team_results counts 2v2 partners only: for two players' 1v1 record against each other use"
                      " head_to_head", self.call("team_results", player_id=A, mode="1v1")["error"])

    def test_two_partners_events_together_are_counted_with_each_event(self):
        out = self.call("team_results", player_id=A, partner_id=B)  # live, an OR counted 24 events as wins (4)
        self.assertEqual((out["player"], out["partner"], out["scope"]),
                         ({"player_id": A, "name": "A"}, {"player_id": B, "name": "B"}, "official events, 2v2"))
        self.assertEqual(self.rows(out, "A and B's 2v2 results together"), [["A", "B", 2, 1, 2, 2, 1]])
        self.assertEqual(self.rows(out, "each of them"), [["1970-01-01", "Duos", 1], ["1970-01-01", "Duos 2", 3]])
        self.assertEqual(self.rows(self.call("team_results", player_id=B, partner_id=A2), "B and A's"),
                         [["B", "A", 2, 1, 2, 2, 1]])  # A2 is a record of A
        none = self.call("team_results", player_id=A, partner_id=C)
        self.assertEqual((none["notes"], none["tables"]), (["A and C have no official 2v2 results together."], []))

    def test_the_best_teammate_is_named_by_best_finish_not_by_events(self):  # live, 2026-12-30
        db = sqlite3.connect(self.path)
        try:
            db.execute("INSERT INTO teams VALUES (90, ?, ?)", (D, F))
            db.executemany("INSERT INTO placements VALUES ('e2b', ?, 1, 90, 'startgg', 't')", [(D,), (F,)])
            db.commit()
            notes = " ".join(self.call("team_results", player_id=D)["notes"])  # C and D were 2nd at the Duos
            self.assertIn("D's best teammate by results is F: a best finish of 1st, with 1 win, 1 medal and 1 top 8 in 1"
                          " event.", notes)
        finally:
            db.execute("DELETE FROM placements WHERE event_id = 'e2b' AND placement = 1")
            db.execute("DELETE FROM teams WHERE team_id = 90")
            db.commit()
            db.close()

    def test_without_a_partner_it_lists_every_partner_the_most_events_first(self):
        out = self.call("team_results", player_id=A)  # live, q06 counted joined rows: "Raydish (8,218 events)"
        self.assertEqual(self.rows(out, "A's 2v2 partners"), [["B", B, 2, 1, 2, 2, 1]])
        self.assertEqual(out["notes"], ["A has 2 official 2v2 results with 1 partner."])
        self.assertEqual(self.rows(self.call("team_results", player_id=C), "C's 2v2 partners"), [["D", D, 1, 0, 1, 1, 2]])
        self.assertEqual(self.call("team_results", player_id=E)["notes"], ["E has no official 2v2 results."])

    def test_a_partner_must_be_another_player_and_players_are_given_by_id(self):
        self.assertIn("player_id and partner_id are both A", self.call("team_results", player_id=A, partner_id=A2)["error"])
        self.assertIn("not a name: call resolve_player", self.call("team_results", player_id=A, partner_id="B")["error"])
        self.assertIn("team_results", [t["function"]["name"] for t in react.TOOLS])
        self.assertIn("  - two players as a team, who a player has played with in 2v2, or their best teammate: team_results\n", react.SYSTEM)
        self.assertIn("  - a player's stats, record, profile or card: player_results with no top, every count in one call\n",
                      react.SYSTEM)


class HeadToHeadTest(Fixture):
    def test_the_record_is_the_first_players_with_each_set_and_names_next_to_ids(self):
        out = self.call("head_to_head", player_id=A, opponent_id=B)
        self.assertEqual((out["player"], out["opponent"]), ({"player_id": A, "name": "A"}, {"player_id": B, "name": "B"}))
        self.assertEqual(self.rows(out, "A's 1v1 record against B"), [["A", A, "B", B, 3, 0, 3, 8, 1, 0]])
        self.assertEqual(self.rows(out, "each 1v1 set between them"), [  # not the forfeit, the tie or the crew battle
            ["Cup", "1970-01-01", "A", A, 3, 1], ["Cup", "1970-01-01", "A", A, 3, 0], ["League", "1970-01-01", "A", A, 2, 0]])
        self.assertEqual(self.rows(self.call("head_to_head", player_id=B, opponent_id=A), "B's 1v1 record against A"),
                         [["B", B, "A", A, 0, 3, 3, 1, 8, 0]])

    def test_each_set_leads_with_its_event_named_without_a_mode_its_tournament_repeats(self):
        named = [(t, e, templates.set_event(t, e)) for t, e in [
            ("Brawlhalla World Championship Expo 2022", "1v1"), ("CEO 2025", "Brawlhalla Singles (1v1)"),
            ("North America - Winter Championship 2023", "Brawlhalla Championship 1v1"), ("Cup", None),
            ("DreamHack Atlanta 2019", "Brawlhalla World Championship 1v1"),
            ("Brawl League Masters - Season 4 (NA)", "Top 8 Finals Brawlhalla")]]
        self.assertEqual([n for _, _, n in named], [
            "Brawlhalla World Championship Expo 2022", "CEO 2025", "North America - Winter Championship 2023", "Cup",
            "DreamHack Atlanta 2019 / Brawlhalla World Championship 1v1",  # says more than the mode
            "Brawl League Masters - Season 4 (NA) / Top 8 Finals Brawlhalla"])  # a phase of a split tournament
        self.assertIn("- Name a set or a result by its event, written short (BCX 2022, Winter Royale 2023), not by its"
                      " date.", react.SYSTEM)

    def test_the_model_reads_that_it_counts_sets_and_where_placements_are(self):
        description = " ".join(next(t["function"]["description"] for t in react.TOOLS
                                    if t["function"]["name"] == "head_to_head").split())
        self.assertIn("It counts sets, not placements: for where they placed at the same events, such as how often one"
                      " finished behind the other, use run_sql on v_results.", description)  # q44 seed 2 counted sets

    def test_each_side_of_the_sets_is_its_own_filter_since_an_or_reads_every_set(self):
        ran = " ".join(self.call("head_to_head", player_id=A, opponent_id=B)["ran"])
        self.assertIn(f"WHERE s.winner_id = {A} AND s.loser_id = {B} UNION ALL", ran)
        self.assertNotIn(" OR ", ran)

    def test_2v2_meetings_are_counted_apart_from_the_1v1_record(self):
        self.assertIn("In 2v2, A and B never met on opposite teams.",  # partners, never opponents
                      self.call("head_to_head", player_id=A, opponent_id=B)["notes"])
        out = self.call("head_to_head", player_id=A, opponent_id=C)
        self.assertEqual(self.rows(out, "A's 1v1 record"), [["A", A, "C", C, 0, 1, 1, 0, 3, 0]])  # the DQ doesn't count
        self.assertIn("In 2v2, A's teams and C's teams met in 1 set: A's side won 1 and lost 0, and C's side won 0 and"
                      " lost 1. Those aren't in the 1v1 record.", out["notes"])  # both sides, so it reads as whose
        self.assertIn("In 1v1, A won 0 and lost 1 of their 1 set against C; C won 1 and lost 0.", out["notes"])

    def test_a_mode_keeps_one_of_the_two(self):  # qwen3:8b passed mode 17 times in the model comparison, refused
        one = self.call("head_to_head", player_id=A, opponent_id=C, mode="1v1")
        self.assertEqual(self.rows(one, "A's 1v1 record"), [["A", A, "C", C, 0, 1, 1, 0, 3, 0]])
        self.assertFalse([n for n in one["notes"] if "2v2" in n])
        two = self.call("head_to_head", player_id=A, opponent_id=C, mode="2v2")
        self.assertEqual(self.rows(two, "A's teams against C's teams in 2v2"), [["A", A, "C", C, 1, 0, 1]])
        self.assertEqual(two["notes"], ["In 2v2, A's teams and C's teams met in 1 set: A's side won 1 and lost 0, and"
                                        " C's side won 0 and lost 1."])
        self.assertIn("2v2 sets between their teams", two["scope"])
        self.assertIn("mode is '1v1' or '2v2'", self.call("head_to_head", player_id=A, opponent_id=C, mode="3v3")["error"])

    def test_unscored_sets_are_flagged_and_players_who_never_met_get_a_record_of_zero(self):
        out = self.call("head_to_head", player_id=A, opponent_id=D)
        self.assertEqual(self.rows(out, "A's 1v1 record"), [["A", A, "D", D, 1, 0, 1, None, None, 1]])
        self.assertIn("1 of the 1 sets has no recorded score, so the games leave it out: say the record includes sets"
                      " with no recorded score.", out["notes"])
        out = self.call("head_to_head", player_id=E, opponent_id=F)
        self.assertEqual(([t["what"] for t in out["tables"]], self.rows(out, "E's 1v1 record")),
                         (["E's 1v1 record against F, in sets"], [["E", E, "F", F, 0, 0, 0, None, None, 0]]))
        self.assertEqual(out["notes"], ["E and F have no counted 1v1 sets against each other at official events (DQs,"
                                        " forfeits and ties aren't counted).", "In 2v2, E and F never met on opposite teams."])

    def test_players_are_given_by_id_and_a_merged_record_is_the_person(self):
        out = self.call("head_to_head", player_id=A2, opponent_id=B)
        self.assertEqual(self.rows(out, "A's 1v1 record against B")[0][4:7], [3, 0, 3])
        self.assertIn(f"player_id {A2} is another record of A (player_id {A}): these are the person's.", out["notes"])
        self.assertEqual(self.call("head_to_head", player_id=A, opponent_id=A2)["error"],
                         "player_id and opponent_id are both A: pass the two players' player_ids")
        self.assertIn("opponent_id is the number resolve_player returns, not a name: call resolve_player with 'B'",
                      self.call("head_to_head", player_id=A, opponent_id="B")["error"])
        self.assertEqual(self.call("head_to_head", player_id=A)["error"],
                         "head_to_head needs opponent_id: head_to_head takes player_id, opponent_id, mode, year, since,"
                         " until, region, event")


class RankPlayersTest(Fixture):
    def test_players_are_ranked_with_every_tie_and_the_split_by_mode(self):
        out = self.call("rank_players", by="wins")
        self.assertEqual(out["scope"], "official events, 1v1 and 2v2")
        self.assertEqual(self.rows(out, "players ranked by wins (1st places), everyone ranked 5th or better"),
                         [[1, "A", A, 3, 2, 1, 1], [2, "B", B, 2, 1, 1, 1], [2, "C", C, 2, 2, 0, 1]])
        self.assertEqual(out["tables"][0]["columns"], ["rank", "player", "player_id", "wins", "1v1", "2v2", "crew battles"])
        self.assertEqual(out["notes"], [
            "Players on the same rank are tied: give them the same place.",
            "A tournament's 1v1 and 2v2 are separate events, and each counts: wins (1st places) at both count twice. Say so.",
            "The crew battles column counts each player's crew battles among these: a crew's placement is a team result,"
            " counted as 1v1. They're already in the total: never add them to it. Say so."])
        self.assertEqual([row[:4] for row in self.rows(self.call("rank_players", by="top8s", top=1), "players ranked")],
                         [[1, "A", A, 5], [1, "B", B, 5]])  # a cutoff never splits a tie
        self.assertEqual([row[1] for row in self.rows(self.call("rank_players", by="medals", top=2), "players ranked")],
                         ["A", "B", "C"])

    def test_a_mode_a_year_and_an_event_narrow_the_ranking_and_the_scope_says_so(self):
        out = self.call("rank_players", by="wins", mode="1v1")
        self.assertEqual((out["scope"], out["tables"][0]["columns"]),
                         ("official events, 1v1", ["rank", "player", "player_id", "wins", "crew battles"]))
        self.assertEqual(self.rows(out, "players ranked"), [[1, "A", A, 2, 1], [1, "C", C, 2, 1], [3, "B", B, 1, 1]])
        self.assertEqual(self.rows(self.call("rank_players", by="wins", mode="2v2"), "players ranked"),
                         [[1, "A", A, 1], [1, "B", B, 1]])  # no crew battles in 2v2
        cup = self.call("rank_players", by="wins", event="cup 2020")
        self.assertEqual((cup["scope"], cup["event"]["status"]),
                         ("official events, 1v1 and 2v2, at the 2 events the name means", "confident"))
        self.assertEqual(self.rows(cup, "players ranked"), [[1, "A", A, 2, 1, 1, 0], [2, "B", B, 1, 0, 1, 0]])
        empty = self.call("rank_players", by="wins", year=2026)
        self.assertEqual((self.rows(empty, "players ranked"), empty["notes"]), ([], [
            "No player has any wins (1st places) here (official events, 1v1 and 2v2, in 2026), so the ranking is empty."]))

    def test_a_series_with_regional_championships_counts_them_apart_and_statuses_come_first(self):
        out = self.call("rank_players", by="wins", event="cup")
        self.assertEqual(out["tables"][0]["columns"][-1], "at regional championships")
        self.assertEqual(self.rows(out, "players ranked"), [[1, "A", A, 2, 1, 1, 0, 0], [2, "B", B, 1, 0, 1, 0, 0]])
        self.assertEqual(sorted(note.split(" (")[0] for note in out["notes"][:2]), ["Dreamland", "League Week 1"])
        self.assertEqual(out["notes"][-1], "'cup 2021' was held as several regional championships, all counted here: 'at"
                                           " regional championships' counts each player's wins at them. Say whether your"
                                           " answer counts them.")

    def test_an_exact_placement_is_counted_alone_with_its_ties(self):
        out = self.call("rank_players", placement=3)
        self.assertEqual(out["tables"][0]["columns"], ["rank", "player", "player_id", "placed 3rd", "1v1", "2v2",
                                                       "crew battles"])
        self.assertEqual(self.rows(out, "players ranked by 3rd places, everyone ranked 5th or better"),
                         [[1, "A", A, 1, 0, 1, 0], [1, "B", B, 1, 0, 1, 0], [1, "C", C, 1, 1, 0, 0], [1, "F", F, 1, 1, 0, 0]])
        doubles = self.call("rank_players", by="wins", placement="3rds", mode="2v2")  # the exact place decides
        self.assertEqual([row[1] for row in self.rows(doubles, "players ranked by 3rd places")], ["A", "B"])
        self.assertIn("placement is a whole number", self.call("rank_players", placement="last")["error"])

    def test_a_placement_brackets_dont_give_points_to_the_nearest_one_they_do(self):
        out = self.call("rank_players", placement=512)
        self.assertIn("Call again with placement=513", out["notes"][0])
        for usual in (1, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513):
            self.assertIsNone(templates.unusual_place(usual), usual)

    def test_past_the_rows_listed_a_tie_group_is_counted_whole_not_split(self):
        with patch.object(templates, "RANKED_AT_MOST", 2):
            out = self.call("rank_players", by="wins")
        self.assertEqual(self.rows(out, "players ranked"), [[1, "A", A, 3, 2, 1, 1]])
        self.assertTrue(out["notes"][0].startswith("Past 2 rows a tie isn't split, so these players are counted but not"
                                                   " listed: 2 tied at rank 2 with 2 wins each. Narrow the question"))

    def test_arguments_it_cant_use_get_errors_and_an_event_must_be_one_tournament(self):
        self.assertEqual(self.call("rank_players", by="points")["error"], "by is 'wins', 'medals', 'top8s', 'top16s' or 'top32s', not 'points'")
        self.assertEqual(self.rows(self.call("rank_players", by="Top 32"), "players ranked by top 32s")[0][:2], [1, "A"])
        self.assertEqual(self.rows(self.call("rank_players", by="Top 8s"), "players ranked by top 8s")[0][:2], [1, "A"])
        self.assertEqual(self.rows(self.call("rank_players", by="titles"), "players ranked by wins")[0][:2], [1, "A"])
        self.assertEqual(self.call("rank_players")["error"],
                         "rank_players needs by ('wins', 'medals', 'top8s', 'top16s' or 'top32s') or placement (an exact place, such as 17)")
        self.assertEqual(self.call("rank_players", by="wins", mode="crew")["error"], "mode is '1v1' or '2v2', not 'crew'")
        out = self.call("rank_players", by="wins", event="league")
        self.assertEqual(([t["what"] for t in out["tables"]], out["ran"]), (["the closest events"], []))
        self.assertTrue(out["notes"][0].endswith("Call again with one tournament's name, as listed here."))


class WinStreaksTest(Fixture):
    def test_a_streak_ends_at_any_other_placement_and_the_modes_are_apart(self):
        win, lost = (1, "T", "1v1", "2020", "standard"), (2, "T", "1v1", "2020", "standard")
        found = templates.streaks_of([win, win, lost, lost, win])
        self.assertEqual([(len(wins), end) for wins, end in found], [(2, lost), (1, None)])
        self.assertEqual(templates.streaks_of([lost]), [])
        out = self.call("win_streaks")
        # A won the Cup, then placed 2nd in the League, then won the crew battle; B's crew battle follows a 5th
        self.assertEqual([r[:5] for r in self.rows(out, "the longest win streaks")][0][4], 2)
        self.assertEqual([r[1:5] for r in self.rows(out, "the longest win streaks")][0], ["C", C, "1v1", 2])
        self.assertIn("Crew battles count as 1v1", " ".join(out["notes"]))
        self.assertIn("an event the player didn't enter doesn't", " ".join(out["notes"]))  # an answer said it did
        doubles = self.rows(self.call("win_streaks", mode="2v2"), "the longest win streaks")
        self.assertEqual([(r[1], r[4], r[9]) for r in doubles], [("A", 1, "3rd at Duos 2, 1970-01-01"),
                                                              ("B", 1, "3rd at Duos 2, 1970-01-01")])

    def test_one_players_streaks_and_a_player_without_a_win(self):
        out = self.call("win_streaks", player_id=C)
        self.assertEqual([r[4] for r in self.rows(out, "C's win streaks")], [2])
        self.assertEqual(len(self.rows(out, "the events of C's longest streak")), 2)
        none = self.call("win_streaks", player_id=D)
        self.assertEqual((none["tables"], none["notes"][-1]), ([], "D has no official win here (official events, 1v1 and"
                                                                  " 2v2)."))
        narrowed = self.call("win_streaks", year=2020)
        self.assertIn("Only the results in 2020 count here", " ".join(narrowed["notes"]))


if __name__ == "__main__":
    unittest.main()

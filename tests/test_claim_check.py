import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
import claim_check  # noqa: E402


def texts(found):
    return [c.text for c in found]


class ReferralTest(unittest.TestCase):
    def test_sending_the_user_to_the_database_or_deferring_the_analysis_is_found(self):
        for answer in ["For the full medal count, you can query v_player_medals.",  # live, finding 22
                       "To confirm their highest placement, further analysis of each event would be needed.",  # 26
                       "Run this query to see every set.", "Check the v_results view for the rest.",
                       "This would require additional queries."]:
            with self.subTest(answer=answer):
                self.assertTrue(claim_check.referrals(answer), answer)

    def test_a_fenced_block_of_sql_is_found_whole_and_taken_out(self):
        answer = "Here it is:\n\n```sql\nSELECT COUNT(*)\nFROM v_results\n```\n\nmegD has 2 results."
        self.assertEqual(texts(claim_check.referrals(answer)), ["```sql\nSELECT COUNT(*)\nFROM v_results\n```"])
        self.assertEqual(claim_check.without_code(answer), "Here it is:\n\nmegD has 2 results.")

    def test_a_link_for_the_user_or_a_statement_about_the_data_is_no_referral(self):
        for answer in ["You can check the bracket at https://start.gg/tournament/bcx-2022.",
                       "The data covers official events only.", "megD's results are in the table below."]:
            with self.subTest(answer=answer):
                self.assertEqual(claim_check.referrals(answer), [])


class JudgmentTest(unittest.TestCase):
    def test_calling_a_result_wrong_is_found(self):
        for answer in ["The 513th at Combo Breaker Online 2020 is likely a data anomaly.",  # live, finding 27
                       "This conflicts with the stat card's 10 golds.",  # finding 22
                       "There's a discrepancy between the two counts.", "That placement may be an error."]:
            with self.subTest(answer=answer):
                self.assertTrue(claim_check.judgments(answer, "renivic's 2v2 placements", ""), answer)

    def test_a_denied_judgment_a_question_about_errors_or_a_marker_in_view_isnt_checked(self):
        self.assertEqual(claim_check.judgments("There is no discrepancy: both say 12.", "on the card", ""), [])
        self.assertEqual(claim_check.judgments("That isn't an error in the data.", "what?", ""), [])
        self.assertEqual(claim_check.judgments("It's likely a data error.", "is the 513th an error?", ""), [])
        self.assertEqual(claim_check.judgments("Its standings are a data error.", "sea league week 1",
                                               '{"status": "placements_unreliable"}'), [])

    def test_overlapping_patterns_give_one_claim(self):
        self.assertEqual(texts(claim_check.judgments("It is likely an error in the data.", "q", "")), ["likely an error"])


class RoundFiveTest(unittest.TestCase):
    def test_placeholder_slots_are_found_and_links_or_the_page_note_are_not(self):
        slots = "**Opponent**: [Opponent Name]\n**Wins**: [X] wins, a X-Y record"  # live, finding 33
        self.assertEqual(texts(claim_check.placeholders(slots)), ["[Opponent Name]", "[X]", "X-Y"])
        self.assertEqual(claim_check.placeholders("See [the bracket](https://start.gg/x) and [The page showed it]"), [])

    def test_a_relaxation_and_a_characterization_are_found_unless_the_question_uses_one(self):
        self.assertEqual(texts(claim_check.relaxed("I removed the 5-set minimum, so here they are.")),
                         ["removed the 5-set minimum"])
        self.assertEqual(texts(claim_check.characterizations("Raydish dominates the head-to-head series.", "q")),
                         ["dominates"])  # live, finding 35: a 2-1 series
        self.assertEqual(claim_check.characterizations("It was dominated by Zivai.", "the most dominant win"), [])
        self.assertEqual(claim_check.characterizations("Neither player dominated.", "q"), [])
        self.assertEqual(claim_check.characterizations("Zivai's most dominant win was BCX 2023.", "q"), [])


class WritingTest(unittest.TestCase):
    def test_tool_talk_is_found_and_a_sentence_keeps_its_facts_without_it(self):
        said = "Phazon's 12 golds are 2v2 1st places (checked with `player_results(player_id=147522)`)."  # finding 32
        self.assertEqual([c.text.strip() for c in claim_check.tool_talk(said)],
                         ["(checked with `player_results(player_id=147522)`)"])
        facts = lambda text: bool(re.search(r"\d", text))  # noqa: E731
        self.assertEqual(claim_check.without_tool_talk(said, facts), "Phazon's 12 golds are 2v2 1st places.")
        self.assertEqual(claim_check.without_tool_talk("I used `rank_pairs` to rank them. Wess leads, 34 sets.", facts),
                         "Wess leads, 34 sets.")
        self.assertEqual(claim_check.tool_talk("The player results are below."), [])

    def test_a_tool_name_cut_out_of_a_sentence_leaves_its_neighbours_apart(self):  # the final run's "by thewith"
        facts = lambda text: bool(re.search(r"\d", text))  # noqa: E731
        said = "megD has won 2 official events, as confirmed by the player_results tool with top=1. The data shows 2 wins."
        self.assertEqual(claim_check.without_tool_talk(said, facts),
                         "megD has won 2 official events, as confirmed by the with top=1. The data shows 2 wins.")
        self.assertEqual(claim_check.without_tool_talk("Phazon has 12 2v2 wins, as confirmed by `player_results`"
                                                       " (mode=\"2v2\", no top).", facts),
                         "Phazon has 12 2v2 wins, as confirmed by (mode=\"2v2\", no top).")
        self.assertEqual(claim_check.without_tool_talk("Raydish has 6 wins\n`player_results` gives 3 medals.", facts),
                         "Raydish has 6 wins\ngives 3 medals.")  # a line break the match took stays

    def test_an_order_said_to_be_requested_is_found_only_when_the_question_asked_for_none(self):
        said = "Here are the three sets, most recent first as requested:"  # live, finding 35
        self.assertEqual(texts(claim_check.unasked(said, "what are the three sets that volst vs'd raydish")),
                         ["as requested"])
        self.assertEqual(claim_check.unasked(said, "list them newest first"), [])

    def test_a_past_ranking_is_a_claim_unless_it_says_it_cant_be_told(self):
        ever = "has there ever been a pr:ed player with the name diddy"
        for said in ("Diddy has never been ranked in the official Power Rankings.",
                     "Career earnings confirm they held an official Power Rankings standing in the past.",
                     "The metrics list their historical PR."):  # live, 2026-12-25 and 26
            self.assertEqual([c.kind for c in claim_check.past_rankings(said, "what is diddy's pr")], ["ranking"], said)
        yes = "Yes, there has been a player named diddy. Whether they were ever ranked can't be told."
        self.assertEqual(texts(claim_check.past_rankings(yes, ever)), ["Yes, there has been a player named diddy."])
        for said in ("I can't tell from this data whether diddy has ever been ranked.",
                     "The data holds no past Power Rankings, so how long they were #1 isn't recorded.",
                     "Raydish is ranked 6th in the NA Power Rankings as of 2026-11-17.",
                     "Boomie has never won Worlds in 1v1.", "Past rankings aren't in the data."):
            self.assertEqual(claim_check.past_rankings(said, ever), [], said)
        self.assertEqual(claim_check.past_rankings("Yes, Raydish is ranked 6th in 1v1.", "is raydish pr'd"), [])


class DraftTest(unittest.TestCase):
    def test_draft_talk_loses_its_clause_or_its_sentence_and_a_correction_label_goes(self):
        facts = lambda text: bool(re.search(r"[0-9]", text))  # noqa: E731
        said = ("The previous answer incorrectly stated a 2-1 record against experiencedoa; the actual record is 0-3."
                " The best is woolala, 3-0.")  # live, finding 34
        self.assertEqual(claim_check.without_draft_talk(said, facts),
                         ("the actual record is 0-3. The best is woolala, 3-0.",
                          ["The previous answer incorrectly stated a 2-1 record against experiencedoa;"]))
        self.assertEqual(claim_check.without_draft_talk("My previous answer was wrong. Zivai leads, 5-2.", facts)[0],
                         "Zivai leads, 5-2.")
        self.assertEqual(claim_check.without_draft_label("**Corrected Answer:**\nZivai leads, 5-2."), "Zivai leads, 5-2.")


class UnfilteredDqsTest(unittest.TestCase):
    PLACED = ("run_sql", {"query": "SELECT placement FROM v_results WHERE player_id = 1 AND placement > 32"})

    def flagged(self, answer, *lookups, in_view=""):
        return texts(claim_check.unfiltered_dqs(answer, lookups, in_view))

    def test_an_answer_that_leaves_dqs_out_needs_a_lookup_that_did(self):
        for said in ("excluding DQs", "not counting DQ's", "not including the DQs", "without disqualifications"):
            self.assertEqual(self.flagged(f"Their placements outside the top 32, {said}, are 97th.", self.PLACED), [said])
        one_event = ("run_sql", {"query": "SELECT match_id FROM v_match_results WHERE player_id = 1 AND event_id = 'e'"})
        self.assertEqual(self.flagged("Not counting DQs, 97th.", self.PLACED, one_event), ["Not counting DQs"])

    def test_a_lookup_that_told_them_apart_or_an_answer_about_sets_passes(self):
        said = "Excluding DQs, 49th."
        self.assertEqual(self.flagged(said, ("run_sql", {"query": "SELECT 1 FROM v_results WHERE event_id NOT IN (SELECT"
                                                         " event_id FROM v_no_shows WHERE player_id = 1)"})), [])
        self.assertEqual(self.flagged(said, ("player_results", {}), in_view="Left out: 5 no-shows (DQs)"), [])
        self.assertEqual(self.flagged("12 sets won, excluding DQs.", ("run_sql", {"query": "SELECT * FROM v_match_results"})), [])
        self.assertEqual(self.flagged("I can't tell which are left without DQs.", self.PLACED), [])


class DeniedDqsTest(unittest.TestCase):
    READ = '{"template": "player_results", "player": {"player_id": 1, "name": "A"}, "notes": []}'

    def flagged(self, answer, in_view=""):
        return texts(claim_check.denied_dqs(answer, in_view))

    def test_a_no_needs_player_results(self):
        for said in ("did not DQ", "didn't disqualify", "did not get disqualified", "was not disqualified", "wasn't DQ'd"):
            self.assertEqual(self.flagged(f"No, A {said} at the Open."), [said])
            self.assertEqual(self.flagged(f"No, A {said} at the Open.", self.READ), [])
        asked_again = '{"template": "player_results", "event": {"name": "open", "status": "ambiguous"}}'
        self.assertEqual(self.flagged("A did not DQ at the Open.", asked_again), ["did not DQ"])

    def test_a_yes_a_total_and_dqs_left_out_pass(self):
        for said in ("Yes, A DQ'd at the Open.", "A has never been DQ'd.", "A has been DQ'd from 8 events, not counting 2v2.",
                     "Not counting DQs, A placed 49th.", "A did not enter the Open."):
            self.assertEqual(self.flagged(said), [])


if __name__ == "__main__":
    unittest.main()

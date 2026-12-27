"""Claims an answer makes that no tool makes (decided 2026-11-20; docs/agent-mechanisms.md, M3): the user sent to the
database, and a result judged wrong.

- A referral: the answer tells the user to run a query, or to look in the database, a view or a table, or says that
  further analysis would be needed, instead of running it. Live, an answer told the user to query v_player_medals
  themselves, a view it never queried, and another ended "To confirm their highest placement, further analysis ...
  would be needed" (docs/web-app-testing-notes.md, findings 22 and 26). The user can't run queries; the agent can.
- A judgment: the answer calls a result an anomaly, an error, a glitch, an inconsistency or a conflict, when no tool
  result in view says the data is wrong there. Live, Renivic's 513th place at Combo Breaker Online 2020 was "likely a
  data anomaly" (2,296 players placed there), and a card's figure was "in conflict" with a result of another mode
  (findings 22 and 27). A tool says the data is wrong where it marks a status (placements_unreliable, cancelled, held
  out) or unscored sets; with such a marker in view, or a question that asks about errors itself, judgments aren't
  checked. Nor is a judgment the answer denies ("this isn't an error").

Three more kinds since 2026-11-21 (round five):
- A placeholder: a slot where a fact should be, "[Opponent Name]", "[X]", "X wins", "X-Y". Live, an answer gave a
  template of slots for volst's best record and never queried again (docs/web-app-testing-notes.md, finding 33).
- A relaxation: the answer says it removed a condition (a filter, a minimum) right after a query that returned no
  rows, when no query ran without it (finding 33: "without the 5-set minimum", then slots).
- A characterization the record doesn't state: "dominates", "crushed", "one-sided", "far superior". Live, a 2-1 series
  was "Raydish dominates the head-to-head" (finding 35). Not checked when the question uses such a word itself ("the
  most dominant win" is a defined measure, and "dominant" isn't one of the words).

One more since 2026-12-26: a past ranking. The data holds one date's Power Rankings, so no answer can say that someone
was ranked before it, never was, or for how long. Live, a player missing from it had "never been ranked", and once the
tool said it holds no history, an answer still invented a "historical PR standing" that "confirms" one. A sentence that
says it can't be told is no claim. A yes or no that opens the answer to such a question is one, whatever follows it.

And one more: "excluding DQs", when no lookup told no-shows from results that were played (DQS_LEFT_OUT). Live, a list
of Boomie's low placements said so over five no-shows, from a query with no such condition.

And one more since 2026-12-27: "didn't DQ", when no player_results call was read. It marks no-shows and DQs after playing;
the views of sets and entries show neither. Asked if Phazon DQ'd at an event they had played at first, all 10 wrong
answers of the retest came without that call, and all 20 with it were right.

And two about the answer's writing (M5, round five): tool talk, a call or a tool the answer names
("`player_results(player_id=147522)`"), which live listed a reply's calls in backticks (finding 32); and an order
said to be requested when the question asked for none ("most recent first ... as requested", finding 35).

A referral, a relaxation or an unasked "as requested" states nothing, so it's left out with no line saying so (SILENT);
tool talk loses only its own words; the other kinds go with the left-out line, as an unconfirmed number does.

Each found claim is a number_check.Claim, so number_check.without can leave it out of a final text."""

import re

from number_check import Claim, units
from templates import TEMPLATES

FLAGS = re.I
REFERRALS = [re.compile(p, FLAGS) for p in [
    r"\b(?:run|execute|use|try|write)\s+(?:this|the\s+following|a|an|the|your\s+own)\s+(?:sql\s+)?(?:quer(?:y|ies)|sql)\b",
    r"\bquery(?:ing)?\s+(?:the\s+)?(?:database|db|dataset|data\s+directly|view|table|v_\w+)\b",
    r"\b(?:you|users?|one)\s+(?:can|could|may|might|should|would\s+need\s+to|need\s+to|will\s+need\s+to)\s+"
    r"(?:query|run\s+(?:a|the|this)\s+query|write\s+a\s+query|check\s+the\s+(?:database|view|table)|look\s+(?:at|in)\s+the"
    r"\s+(?:database|view|table))\b",
    r"\b(?:check|look\s+(?:at|in|up\s+in)|consult|inspect|examine)\s+(?:the\s+)?(?:database|db|v_\w+(?:\s+view)?|\w+\s+"
    r"(?:view|table))\b",
    r"\bfurther\s+(?:analysis|queries|querying|investigation|checks?|research|review)\b(?:\s+[^\s.!?]+){0,8}?\s+"
    r"(?:would|will|may|might|is|are|could)(?:\s+be)?\s+(?:needed|required|necessary)\b",
    r"\b(?:would|will|may|might)\s+(?:need|require)\s+(?:further|additional|more|a\s+separate|another)\s+(?:analysis|quer(?:y|ies)"
    r"|investigation|checks?|research|data|lookups?)\b",
]]
SQL_CODE = re.compile(r"```[^\n]*\n(?:(?!```).)*?\bselect\b(?:(?!```).)*?```", re.I | re.S)  # a fenced block of SQL
JUDGMENTS = [re.compile(p, FLAGS) for p in [
    r"\banomal(?:y|ies|ous)\b",
    r"\bglitch(?:es|ed)?\b",
    r"\bdata\s+(?:error|errors|issue|issues|problem|problems|quality|entry\s+error|inconsistenc(?:y|ies)|discrepanc(?:y|ies))\b",
    r"\b(?:error|errors|mistake|mistakes|typo|bug)\s+in\s+the\s+(?:data|records?|database|results?|standings)\b",
    r"\binconsisten(?:t|cy|cies)\b",
    r"\bdiscrepanc(?:y|ies)\b",
    r"\bconflicts?\s+with\b|\bconflicting\b|\bin\s+conflict\b",
    r"\bcontradict(?:s|ed|ion|ions|ory)?\b",
    r"\b(?:(?:likely|probably|possibly|may\s+be|might\s+be|could\s+be)\s+|seems?\s+(?:to\s+be\s+)?|appears?\s+"
    r"(?:to\s+be\s+)?)(?:an?\s+)?(?:error|mistake|typo|incorrect|wrong|inaccurate|misrecorded|mislabell?ed|outlier)\b",
    r"\b(?:incorrectly|wrongly)\s+(?:recorded|entered|listed|reported)\b|\bmis(?:recorded|labell?ed|reported)\b",
]]
PLACEHOLDERS = [re.compile(p) for p in [
    r"\[(?!The page showed)[A-Z][A-Za-z ]{0,30}\](?!\()",  # [Opponent Name], not a link's [text](url)
    r"\[[XYNxyn]\]",
    r"\b[XY]\s+(?:wins|losses|sets|games|times|events|results|medals|placements)\b",
    r"(?<![\w-])[XY]\s*-\s*[XY](?![\w-])",
]]
RELAXED = re.compile(r"\b(?:removed|removing|relaxed|relaxing|dropped|dropping|lifted|lifting|ignored|ignoring|without)\s+"
                     r"(?:the\s+|that\s+|this\s+|a\s+|an\s+)?(?:[\w-]+\s+){0,3}?(?:condition|filter|minimum|requirement"
                     r"|threshold|restriction|limit|constraint|cutoff)s?\b", re.I)
CHARACTERIZATIONS = re.compile(r"\bdominat(?:es|ed|ing|ion)\b|\bcrush(?:es|ed|ing)\b|\bdestroy(?:s|ed|ing)\b|\boutclass"
                               r"(?:es|ed|ing)?\b|\bone-sided\b|\blopsided\b|\b(?:clearly|far|much|vastly|significantly)\s+"
                               r"(?:better|superior|stronger)\b|\bsuperior\b|\bunstoppable\b|\buntouchable\b", re.I)
ASKS_STRONG = re.compile(r"\b(?:dominan\w*|dominat\w*|crush\w*|destroy\w*|one-sided|lopsided|superior|outclass\w*)", re.I)
# A sentence about part of a series ('dominated the early matches', 'in 2025', 'their last three meetings'), whose
# overall record isn't the yardstick for a characterization of it
PART = re.compile(r"\b(?:early|earlier|recent|recently|lately|last|latest|first|later|since|before|after)\b|\b(?:19|20)\d\d\b",
                  re.I)
RANKING_WORD = r"(?:pr|p\.r\.|power[ -]rank(?:ed|ings?)?)"
PAST_RANKING = [re.compile(p, FLAGS) for p in [
    r"\b(?:has|have|had|was|were)\s+(?:never|once|previously|formerly|historically)\s+(?:been\s+)?(?:\w+\s+){0,2}?"
    r"(?:ranked|pr['’:]?e?d|on\s+the\s+(?:official\s+)?" + RANKING_WORD + r")\b",
    r"\b(?:has|have|had)\s+(?:ever\s+)?been\s+(?:\w+\s+){0,2}?(?:ranked|pr['’:]?e?d|on\s+the\s+(?:official\s+)?"
    + RANKING_WORD + r")\b",
    r"\b(?:held|achieved|attained|earned|reached|received|never\s+(?:made|reached|had))\s+(?:\w+\s+){0,3}?"
    + RANKING_WORD + r"\b",
    r"\b(?:historical|past|previous|former)\s+(?:official\s+)?" + RANKING_WORD + r"\b",
]]
# What makes a sentence about past rankings no claim: it says the data doesn't hold them
CANT_TELL = re.compile(r"\b(?:can(?:no|['’])t|cannot|could\s*n[o'’]t|unable|unknown|impossible|whether|if|unclear|only|no\s+"
                       r"(?:way|record|data|information|past|historical|earlier|previous)|(?:not|n['’]t)\s+(?:\w+\s+){0,3}?"
                       r"(?:in|hold|have|contain|include|store|stored|record|recorded|available|keep|show|say|tell|mean))\b",
                       re.I)
ASKS_PAST_RANKING = re.compile(r"(?=.*(?:\bpr\b|\bpr\s?['’:]?e?d\b|\bpr\s?#?1\b|\bpower[ -]rank|\branked\b))"
                               r"(?=.*(?:\bever\b|\bused\s+to\b|\bhow\s+long\b|\bonce\b|\bpreviously\b|\bbefore\b))", re.I | re.S)
# An answer saying it leaves DQs out, and what in a turn's lookups can back it (unfiltered_dqs)
DQS_LEFT_OUT = re.compile(r"\b(?:exclud(?:es?|ed|ing)|not\s+(?:counting|includ(?:ed|ing))|without(?:\s+counting)?|leav(?:es?|ing)\s+"
                          r"out|left\s+out|ignoring|omitting|filtering\s+out|discounting|other\s+than|aside\s+from)\s+"
                          r"(?:\w+\s+){0,2}?(?:DQ['’]?s?|disqualif\w+|no-shows?|forfeits?)\b", re.I)
TELLS_NO_SHOWS = re.compile(r"no[-_ ]shows?|\bDQ['’]?s?\b|disqualif|forfeit|is_no_contest", re.I)
# An answer saying a player didn't DQ at an event, and the player_results result that can back it (denied_dqs). "Has never
# been DQ'd" is about a total, which a query over the matches can count, so it isn't one
DQ_DENIED = re.compile(r"\b(?:did\s+not|didn['’]t)\s+(?:\w+\s+){0,2}?(?:DQ|disqualif(?:y|ied))\b|\b(?:was|were)(?:\s+not|n['’]t)\s+"
                       r"(?:\w+\s+){0,2}?(?:DQ['’]?e?d|disqualified)\b", re.I)
MARKS_DQS = re.compile(r'"template": "player_results", "player": ')  # one that asks for a clearer event name has no player
PLACEMENTS = re.compile(r"\b(?:v_results|v_entries|v_official_wins|v_medals|v_player_medals|placements)\b", re.I)
SETS = re.compile(r"\b(?:v_match_results|v_bracket_sets|v_sets_1v1|v_set_records|v_win_runs|match_players)\b", re.I)
PLACEMENT_TOOLS = {"player_results", "team_results", "event_results", "rank_players"}
YES_OR_NO = re.compile(r"[\s*_]*(?:yes|no|yep|yeah|nope)\b[\s*_]*[,.:;!—–-]", re.I)
SILENT = {"referral", "relaxed", "unasked", "draft"}  # kinds that state nothing: left out with no line saying so
# A reply to a check written as a correction of the draft the check sent back, which the user never saw (finding 34)
DRAFT_LABEL = re.compile(r"^[ \t>#*_]*(?:corrected|revised|updated|final|amended)\s+(?:answer|response|reply)[*_]*\s*:?[*_]*"
                         r"[ \t]*\n?", re.I | re.M)
DRAFT_TALK = re.compile(r"\b(?:the|my|this)\s+(?:previous|earlier|initial|original|first|prior)\s+(?:answer|response|reply|"
                        r"draft)\b|\bI\s+(?:previously|earlier|initially)\s+(?:stated|said|wrote|listed|gave)\b", re.I)
TOOL_NAMES = ("resolve_player", "resolve_event", "run_sql", *TEMPLATES)  # from the registry, so a new template is in
# A tool's name: bare when it has an underscore, which no word of an answer does; a plain word ('upsets') only in
# backticks or as a call, as "the biggest upsets" is no tool talk
NAMED_TOOL = (r"(?:`(?:" + "|".join(TOOL_NAMES) + r")(?:\s*\([^)\n]*\))?`|\b(?:"
              + "|".join(n for n in TOOL_NAMES if "_" in n) + r")\b(?:\s*\([^)\n]*\))?|\b(?:"
              + "|".join(n for n in TOOL_NAMES if "_" not in n) + r")\s*\([^)\n]*\))")
TOOL_TALK = re.compile(r"\s*\(?\s*(?:(?:checked|confirmed|found|looked\s+up|computed|counted)\s+)?(?:(?:using|via|with|by"
                       r"\s+calling|calling|called|from)\s+(?:the\s+)?)?" + NAMED_TOOL
                       + r"(?:\s+(?:tool|template|call|query))?\s*\)?")
AS_ASKED = re.compile(r"\b(?:as\s+(?:you\s+)?(?:requested|asked(?:\s+for)?)|per\s+your\s+request|as\s+you\s+wanted)\b", re.I)
ASKS_ORDER = re.compile(r"\b(?:order|sort|sorted|first|newest|oldest|latest|recent|chronolog\w*|earliest|ranked|rank)\b",
                        re.I)
NEGATION = re.compile(r"\b(?:no|not|isn't|isn’t|wasn't|wasn’t|aren't|aren’t|without|nor|never|neither)\b(?:\s+\S+){0,3}\s*$",
                      re.I)
# A tool result in view that says the data is wrong somewhere: a status, or sets with no recorded score
MARKERS = ("placements_unreliable", "unreliable", "cancelled", "held_out", "held out", "no recorded score", "unscored")
# A question that asks about errors itself, which an answer may take up
ASKS_ERRORS = re.compile(r"\b(?:error|errors|wrong|mistakes?|anomal\w*|discrepanc\w*|inconsisten\w*|conflict\w*|"
                         r"contradict\w*|typo|bug|glitch\w*|incorrect|accurate|reliable|add\s+up|make\s+sense)\b", re.I)


def found(patterns, text):
    """Each match of the patterns in a text as a Claim of the kind given, in the text's order, overlaps dropped."""
    out = []
    for kind, pattern in patterns:
        out += [Claim(kind, m[0], m.start(), m.end(), ()) for m in pattern.finditer(text)]
    out.sort(key=lambda c: (c.start, -c.end))
    kept, end = [], -1
    for c in out:
        if c.start >= end:
            kept.append(c)
            end = c.end
    return kept


def referrals(answer):
    """The answer's sentences that send the user to the database, and its fenced blocks of SQL."""
    return found([("referral", p) for p in REFERRALS] + [("referral", SQL_CODE)], answer)


def judgments(answer, question, in_view):
    """The answer's judgments that a result is wrong, unless a tool result in view (its text, in_view) marks the data
    as wrong somewhere, or the question asks about errors itself; a denied one doesn't count."""
    if ASKS_ERRORS.search(question) or any(m in in_view.casefold() for m in MARKERS):
        return []
    return [c for c in found([("judgment", p) for p in JUDGMENTS], answer)
            if not NEGATION.search(answer[max(0, c.start - 40):c.start])]


def placeholders(answer):
    """The answer's slots where a fact should be ('[Opponent Name]', '[X] wins')."""
    return found([("placeholder", p) for p in PLACEHOLDERS], answer)


def relaxed(answer):
    """The answer's claims to have removed a condition ('without the 5-set minimum'), for a turn whose last query
    found no rows: react.py checks them only then."""
    return found([("relaxed", RELAXED)], answer)


def characterizations(answer, question):
    """The answer's words for a result that its record doesn't state ('dominates'), unless the question uses one, or
    the sentence is about part of a series (PART). react.py keeps only those whose record in view is close
    (number_check.Window.lopsided)."""
    if ASKS_STRONG.search(question):
        return []
    spans = units(answer)
    def part(c):
        a, b = next(((a, b) for a, b in spans if a <= c.start < b), (c.start, c.end))
        return bool(PART.search(answer[a:b]))
    return [c for c in found([("characterization", CHARACTERIZATIONS)], answer)
            if not NEGATION.search(answer[max(0, c.start - 40):c.start]) and not part(c)]


def past_rankings(answer, question):
    """The answer's claims about Power Rankings before the data's one date, a sentence that says they can't be told left
    out, and a yes or no opening the answer to a question about the past."""
    out = []
    opening = YES_OR_NO.match(answer) if ASKS_PAST_RANKING.search(question) else None
    for a, b in units(answer):
        said = answer[a:b]
        if opening and a < opening.end() and b > opening.start():
            out.append(Claim("ranking", said, a, b, ()))
        elif not CANT_TELL.search(said):
            m = next(filter(None, (p.search(said) for p in PAST_RANKING)), None)
            out += [Claim("ranking", m[0], a + m.start(), a + m.end(), ())] if m else []
    return out


def unfiltered_dqs(answer, lookups, in_view):
    """The answer's claims to leave DQs out, when its placements came from lookups that can't tell a no-show: no result
    in view says anything of DQs, and no query over the placements also read the sets. lookups: (tool, arguments) of
    the calls that ran."""
    if TELLS_NO_SHOWS.search(in_view):
        return []
    queries = [str(arguments.get("query") or "") for name, arguments in lookups if name == "run_sql"]
    if any("v_no_shows" in q or PLACEMENTS.search(q) and SETS.search(q) for q in queries):
        return []
    if not any(PLACEMENTS.search(q) for q in queries) and not PLACEMENT_TOOLS & {name for name, _ in lookups}:
        return []  # about sets, whose views leave DQs out by themselves
    spans = units(answer)
    return [c for c in found([("dqs", DQS_LEFT_OUT)], answer)
            if not any(a <= c.start < b and CANT_TELL.search(answer[a:b]) for a, b in spans)]


def denied_dqs(answer, in_view):
    """The answer's claims that a player didn't DQ, when no player_results result is in view."""
    return [] if MARKS_DQS.search(in_view) else found([("no_dq", DQ_DENIED)], answer)


def tool_talk(answer):
    """The answer's words naming a tool or a call ('using `player_results(player_id=147522)`')."""
    return [Claim("tool", m[0], m.start(), m.end(), ()) for m in TOOL_TALK.finditer(answer) if m[0].strip()]


def unasked(answer, question):
    """The answer's 'as requested' about an order or a form, when the question asked for none."""
    return [] if ASKS_ORDER.search(question) else found([("unasked", AS_ASKED)], answer)


def without_tool_talk(answer, states_facts):
    """The answer without its tool talk: a sentence that states nothing else (states_facts, on what's left of it)
    goes whole, as 'I used rank_pairs to rank them.'; any other loses only the words naming the tool, with a lead-in
    such as 'checked with' ('... 1st places (checked with `player_results(...)`).' keeps its fact)."""
    spans = units(answer)
    dropped = [Claim("tool", answer[a:b], a, b, ()) for a, b in spans
               if TOOL_TALK.search(answer[a:b]) and not states_facts(TOOL_TALK.sub(" ", answer[a:b]))]
    from number_check import without
    out, _ = without(answer, dropped)
    out = TOOL_TALK.sub(cut, out)
    return re.sub(r"[ \t]+([.,;:!?])", r"\1", re.sub(r"[ \t]{2,}", " ", out)).strip()


def cut(m):
    """What a tool's name cut out of an answer leaves: the line breaks the match took, else a space, so the words
    around it never fuse. In the final run, "as confirmed by the player_results tool with top=1" became "as confirmed
    by thewith top=1" (a49 seeds 0 and 2, turn 2; c8 seed 0, turn 4: "bywith")."""
    return "\n" * m[0].count("\n") or " "


def draft_talk(answer):
    """The answer's sentences about its own draft ('the previous answer incorrectly stated ...'), for a turn whose
    answer a check sent back and whose question isn't about the previous answer (react.py)."""
    return found([("draft", DRAFT_TALK)], answer)


def without_draft_talk(answer, states_facts):
    """The answer without its talk about its own draft: the clause up to a colon or semicolon after it ('The previous
    answer missed one: Raydish won 7.' keeps 'Raydish won 7.'), else the sentence, when nothing else in it states a
    fact (states_facts); a sentence with facts and no such clause is kept. Returns (text, what was taken out)."""
    out, cut = answer, []
    for a, b in sorted(units(answer), reverse=True):
        unit = out[a:b]
        m = DRAFT_TALK.search(unit)
        if not m:
            continue
        stop = re.search(r"[:;]", unit[m.end():])
        if stop:
            end = m.end() + stop.end()
            cut.append(unit[:end].strip())
            out = out[:a] + unit[end:].lstrip() + out[b:]
        elif not states_facts(unit[:m.start()] + unit[m.end():]):
            cut.append(unit.strip())
            out = out[:a] + out[b:]
    return re.sub(r"\n{3,}", "\n\n", out).strip(), cut[::-1]


def without_draft_label(answer):
    """The answer without a heading that calls it a correction ('**Corrected Answer:**')."""
    return DRAFT_LABEL.sub("", answer).strip()


def without_code(answer):
    """The answer with its fenced blocks of SQL taken out, which without() can't leave out line by line."""
    return re.sub(r"\n{3,}", "\n\n", SQL_CODE.sub("", answer)).strip()

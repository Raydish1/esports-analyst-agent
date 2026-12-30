"""Template tools, offered to the model beside resolve_player, resolve_event and run_sql (agent/react.py): a tested
query for each of the most common kinds of question, so the model picks a tool and fills in two or three arguments
instead of writing SQL. In the 2026-11-08 evaluation, SQL the model wrote was the first failing stage in 5 of the
held-out set's 12 misses, and in 20 of 38 with retrieval off: one row kept of a team or of a tie, a head-to-head
query that timed out, a format filter holding a mode (docs/experiments.md).

TEMPLATES is the registry: each entry has the tool's name, what the model reads to choose it, its parameters, and the
function that runs it. react.py builds the tool list and dispatches from it, so a template is added here alone.

Every template returns one shape:
    template  its name
    scope     what was counted, for the answer to state
    event     for a template given an event's name: how the name matched, as resolve_event says it
    notes     what the answer must say: an event that wasn't held, a tie, crew battles among the results
    tables    each with what it holds, its columns, its rows and its row count
    ran       the SQL it executed, which react.py moves to the trace: the model doesn't read it
or {error}, for an argument it can't use, written for the model to act on.

The rules they share:
- Every row names players by name, next to their player_ids.
- Every tied row comes back: a cutoff never splits a tie.
- A team is one row with all its players.
- Counts are counted in SQL. A list (a table made optional) is left out, with its row count and a note, when the
  observation would pass tools.TOKEN_BUDGET, as run_sql leaves out a result that large.
- No count whose value the arguments fix is shown (player_results' COUNTS): read as the player's whole record, the
  2nd and 3rd places under top=1, all 0, made answers wrong (decided 2026-11-17).
- Players are given by player_id, from resolve_player, so a name the resolver isn't sure of still goes to the user
  as suggestions. Events are given by name and resolved here, as resolve_event resolves them.
"""

import calendar
import json
import math
import re
import sqlite3
import threading
from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Callable, NamedTuple

from tools import (ABOUT_ALIAS, EVENT_SCORES, IDS_IN_SQL, MODE_WORDS, REGIONS, SQL_SECONDS, TOKEN_BUDGET, cell, connect,
                   quoted, tokens)

EVENTS_AT_MOST = 60  # a name matching more events gets no results, only the closest few to choose from
CANDIDATES = 10
LINKS_AT_MOST = 4  # bracket links are listed for a tournament's events, not for a whole series
SCOPE = "official events"
SETS_SCOPE = "official events, 1v1 sets with one player a side; DQs, forfeits and ties left out"
LEFT_OUT = "{n} rows, too many to show with the rest: narrow the question (an event, a year, a mode, a lower top)."
DECIDED = re.compile(r"\s*\(decided \d{4}-\d{2}-\d{2}\)")  # a curated note's own bookkeeping, not for an answer
CUTS = {1: "wins (1st places)", 3: "medals (placed 3rd or better)", 8: "top 8s (placed 8th or better)",
        16: "top 16s (placed 16th or better)", 32: "top 32s (placed 32nd or better)"}
BY = {"wins": 1, "medals": 3, "top8s": 8, "top16s": 16, "top32s": 32}  # what rank_players counts, and the placement it counts up to
BY_WORDS = {"wins": {"wins", "win", "titles", "title"}, "medals": {"medals", "medal", "podiums", "podium"},
            **{f"top{n}s": {f"top{n}s", f"top{n}", f"top{n}finishes"} for n in (8, 16, 32)}}  # as a model may write them, without spaces or punctuation
# The placements a double elimination bracket gives: 1 to 4, then ties at 5, 7, 9, 13, 17, 25, 33, 49... Asked for "the most
# 512ths", an answer named five players with one each, when the place is 513th (live, 2026-12-26)
USUAL_PLACES = sorted({1, 2, 3, 4} | {n * 2 ** k + 1 for n in (2, 3) for k in range(1, 12)})
RANKED_AT_MOST = 30  # rows of a ranking listed; a tie group past them is counted instead
PLAYER_ARGUMENTS = ("player_id", "opponent_id", "partner_id", "opponent_partner_id", "target_id")  # the arguments that take a player, which person() reads
# An event name that says only the mode, which a list of 1v1 sets leaves out (set_event): 'Brawlhalla Championship
# 1v1', 'Brawlhalla Singles (1v1)', '1v1'. 'World Championship 1v1' says more, and stays
GENERIC_EVENT = re.compile(r"(?:brawlhalla\s*)?(?:championship\s*)?(?:singles|1v1)?\s*(?:\(1v1\))?", re.I)
# player_results' counts after the player and the mode: each one's SQL over a result r, and the cutoffs (top) that fix
# its value, which leave it out. Under top=1, the 2nd and 3rd places were 0 and the top 8s the wins, and answers read
# them as the player's whole record (h03 and h16 in the held-out set's final measurement, docs/experiments.md)
COUNTS = [("results", "COUNT(*)", lambda top: False),
          ("first", "SUM(r.placement = 1)", lambda top: top == 1),
          ("second", "SUM(r.placement = 2)", lambda top: top is not None and top < 2),
          ("third", "SUM(r.placement = 3)", lambda top: top is not None and top < 3),
          ("medals", "SUM(r.placement <= 3)", lambda top: top is not None and top <= 3),
          ("top8", "SUM(r.placement <= 8)", lambda top: top is not None and top <= 8),
          ("best", "MIN(r.placement)", lambda top: top == 1)]
# What the results column counts under a top, as the summary names it: live, a 0 in a column named results read as
# "no 2v2 results" for a player with 25 (docs/web-app-testing-notes.md, finding 16). The web app's cards read the
# summary without a top, by these names: results, first, second, third, top8
COUNTED = {1: "wins", 3: "medals", 8: "top8s"}
BEST_LISTED = 10  # the results at a player's best placement, newest first: a champion's 1st places are their wins
# An event, mode or year argument that asks for no filter: live, event="all" matched Adaptation: Win-ter Takes All,
# and volst's top 8 vanished (finding 17)
NO_FILTER = {"", "all", "any", "every", "everything", "both", "overall", "total", "none", "*", "all events", "every event",
             "any event", "all modes", "both modes", "all years", "any year", "1v1 and 2v2", "1v1 & 2v2", "all time",
             "lifetime", "career"}
REGION = {"type": "string", "description": "these regions' events only: na, eu, sa, brz, sea, aus, mena or jpn, or several,"
                                           " as in 'na, sa, eu'"}  # the region argument of every template that narrows by it
FILTERS = ("event", "mode", "year", "since", "until", "region")


class Refused(ValueError):
    """An argument a template can't use. The message is for the model."""


class Query:
    """One template call's connection to the snapshot. Each statement is kept as it was executed, for the trace."""

    def __init__(self, path, seconds=SQL_SECONDS):
        self.db, self.ran = connect(path, seconds), []

    def rows(self, sql):
        self.ran.append(" ".join(sql.split()))
        return self.db.execute(sql).fetchall()

    def close(self):
        self.db.close()


@dataclass(frozen=True)
class Template:
    name: str
    description: str
    parameters: dict  # {argument: its JSON schema}
    required: tuple
    run: Callable  # (Query, tools, **arguments) -> observation; tools has the snapshot's path and the two resolvers
    needs_rounds: bool = False  # offered only on a snapshot that keeps bracket rounds (tools.has_rounds)
    needs_records: bool = False  # offered only on a snapshot with set records (tools.has_records)

    def schema(self):
        """The tool as the model is offered it."""
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": {"type": "object", "required": list(self.required), "properties": self.parameters}}}

    def call(self, tools, arguments):
        """One call's observation: the result, or {error} for arguments it can't use or a query that failed."""
        takes = f"{self.name} takes {', '.join(self.parameters)}"
        unknown = sorted(set(arguments) - set(self.parameters))
        if unknown:
            return {"error": f"{self.name} has no argument {unknown[0]!r}: {takes}"}
        given = {k: v for k, v in arguments.items() if v is not None and not (
            isinstance(v, str) and (not v.strip() or k in FILTERS and v.strip().casefold() in NO_FILTER))}
        missing = [k for k in self.required if k not in given]
        if missing:
            return {"error": f"{self.name} needs {missing[0]}: {takes}"}
        query = Query(tools.path)
        try:
            return self.run(query, tools, **given)
        except Refused as e:
            return {"error": str(e)}
        except (sqlite3.Error, sqlite3.Warning) as e:
            if "interrupted" in str(e):
                return {"error": f"{self.name} was stopped after {SQL_SECONDS} s. Narrow it: a mode, a year or an event."}
            return {"error": f"{self.name} failed: {type(e).__name__}: {e}"}
        finally:
            query.close()


# What the templates share

def whole(value, name, least=1):
    """An argument as a whole number of at least `least` (None: any): 5, 5.0 or '5', since a model writes numbers as
    text too."""
    if isinstance(value, str) and re.fullmatch(r"\s*-?\d+\s*", value):
        value = int(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or (least is not None and value < least):
        raise Refused(f"{name} is a whole number{'' if least is None else f', {least} or more'}, not {value!r}")
    return value


def person(tools, value, name="player_id"):
    """A player argument as (the person's player_id, their name, the ID given): the number resolve_player returned. A
    name is refused: every name goes through resolve_player, whose doubts go to the user. A merged record's ID is
    the person's."""
    if isinstance(value, str) and not re.fullmatch(r"\s*-?\d+\s*", value):
        raise Refused(f"{name} is the number resolve_player returns, not a name: call resolve_player with {value!r}"
                      " first, and pass the player_id it gives")
    given = whole(value, name, least=None)
    if given not in tools.resolver.canonical:
        raise Refused(f"no player has player_id {given}: pass the player_id resolve_player returns")
    canonical = tools.resolver.canonical[given]
    return canonical, tools.resolver.names.get(canonical), given


def merged(given, player, name):
    """The note for a player given by another of their records' IDs (person), or None."""
    if given == player:
        return None
    return f"player_id {given} is another record of {name} (player_id {player}): these are the person's."


def one_mode(value):
    """A mode argument as '1v1' or '2v2' ('singles' and 'doubles' too). A format isn't a mode."""
    mode = MODE_WORDS.get(value.strip().lower()) if isinstance(value, str) else None
    if mode is None:
        raise Refused(f"mode is '1v1' or '2v2', not {value!r}")
    return mode


def ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def joined(items):
    """'a', 'a and b', 'a, b and c'."""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def cut(top):
    """What a placement cutoff keeps, as a table says it."""
    return "results" if top is None else CUTS.get(top, f"results placed {ordinal(top)} or better")


def counted_as(top):
    """The name of the summary's results column: results, or under a top what it counts (COUNTED)."""
    return "results" if top is None else COUNTED.get(top, f"top{top}s")


def narrowed(top, mode, narrow):
    """What a narrowed player_results counts, as its note says it: 'the wins (1st places) in 2v2'."""
    return " ".join([f"the {cut(top)}" if top else "the results"] + ([f"in {mode}"] if mode else []) + narrow.said)


def table(what, columns, rows, optional=False):
    """One table of a result. optional: a list the result does without when it is over the token budget."""
    out = {"what": what, "columns": columns, "rows": [[cell(v) for v in row] for row in rows], "row_count": len(rows)}
    return {**out, "optional": True} if optional else out


def observation(name, scope, notes, tables, ran, **about):
    """A template's result (the module docstring), with what it is about (event, player) after its name. Tables
    without rows to show are left out. Over TOKEN_BUDGET, the optional tables lose their rows, the largest first, and
    keep their row count with a note."""
    tables = [t for t in tables if t is not None]
    out = {"template": name, **{k: v for k, v in about.items() if v}, "scope": scope, "notes": notes, "tables": tables}
    lists = sorted((t for t in tables if t.pop("optional", False)), key=lambda t: -len(json.dumps(t["rows"])))
    for t in lists:
        if tokens(json.dumps(out, ensure_ascii=False)) <= TOKEN_BUDGET:
            break
        t.update(complete=False, note=LEFT_OUT.format(n=t["row_count"]))
        del t["rows"]
    return {**out, "ran": ran}


@dataclass
class Matched:
    """The events an event name means, for a template: as resolve_event lists them, best first."""
    asked: str
    status: str
    how: str
    events: list
    notes: list  # what an answer must say about the match
    usable: bool  # whether the template can answer for these events

    @property
    def about(self):
        return {"name": self.asked, "status": self.status, **({"matched": self.how} if self.how else {})}


def match_events(tools, name, several=False):
    """The events a name means (tools.EventResolver, as resolve_event). A template answers only for a confident match.
    With several, it also answers for a name whose every word matches several tournaments, each of which it labels;
    a result that merges tournaments (a ranking, a player's results) can't."""
    if not isinstance(name, str) or not name.strip():
        raise Refused("event is the event's name as the question writes it, such as 'winters 2023 na 1v1'")
    found = tools.events.resolve(name, listed=None)
    events, notes, usable = found["events"], [], found["status"] == "confident"
    if found["status"] == "not_found":
        notes.append(found["note"])
    elif found["score"] < EVENT_SCORES["words"]:
        notes.append(f"No event has all the words of {name!r}: these have the most. If one of them is the event meant,"
                     " call again with its name as listed here.")
    elif len(events) > EVENTS_AT_MOST:
        usable = False
        notes.append(f"{name!r} matches {len(events)} events, too many to answer for. Name it more precisely, with a"
                     " year, a region or a mode. These are the closest.")
    elif found["status"] == "ambiguous":
        usable = several
        then = ("Say which one you took the name to mean: the others are different tournaments." if several
                else "Call again with one tournament's name, as listed here.")
        notes.append(f"{name!r} matches {found['tournament_count']} tournaments, the closest name first. {then}")
    about = found["note"].partition(ABOUT_ALIAS)[2]
    if about:
        notes.append(about)
    return Matched(name, found["status"], found.get("matched", ""), events, notes, usable)


def mode_label(event):
    """What an event counts as, as a row says it: '1v1', '2v2', '1v1 (crew battle)', or the format that counts as
    neither."""
    fmt = (event.get("format") or "").replace("_", " ")
    if event["counts_as"] is None:
        return f"{fmt or 'not counted'} (neither 1v1 nor 2v2)"
    return f"{event['counts_as']} (crew battle)" if fmt == "crew battle" else event["counts_as"]


def label(event):
    return f"{event['name']} ({event['start_date']})"


def unanswered(name, found, query):
    """A template's result for an event name it can't answer for: why, and the closest events to choose from."""
    closest = [[e["name"], e["start_date"], mode_label(e), e.get("status")] for e in found.events[:CANDIDATES]]
    listed = table("the closest events", ["event", "date", "mode", "status"], closest) if closest else None
    return observation(name, SCOPE, found.notes, [listed], query.ran, event=found.about)


def in_ids(events):
    return ", ".join(quoted(e["event_id"]) for e in events)


def status_note(event, reason):
    """What an answer must say about an event that wasn't held or whose placements are unreliable, with the data's
    own note on it; None for any other event."""
    reason = DECIDED.sub("", reason or "").strip().rstrip(".")
    about = f" The data's note on it: {reason}." if reason else ""
    if event.get("status") == "cancelled":
        return (f"{label(event)} was not held, so it has no results: say it wasn't held, not that its results are"
                f" missing.{about}")
    if event.get("status") == "placements_unreliable":
        return (f"{label(event)} has unreliable placements, so they aren't results and it has no reliable winner: say"
                f" so, and why.{about}")
    return f"{label(event)} is marked {event['status']}.{about}" if event.get("status") else None


def status_notes(query, events):
    """status_note for each event with a status, for a template that doesn't read the events themselves."""
    marked = [e for e in events if e.get("status")]
    if not marked:
        return []
    reasons = dict(query.rows(f"SELECT event_id, note FROM v_events WHERE event_id IN ({in_ids(marked)})"))
    return [note for note in (status_note(e, reasons.get(e["event_id"])) for e in marked) if note]


def day(value, name, last=False):
    """A since or until argument as an ISO date: '2025-10-01', '2025-10' or '2025' (or 2025), a month or a year
    starting on its first day for since and ending on its last for until."""
    text = str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    m = re.fullmatch(r"(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?", text)
    try:
        year, month, d = int(m[1]), int(m[2] or (12 if last else 1)), m[3] and int(m[3])
        return date(year, month, d or (calendar.monthrange(year, month)[1] if last else 1)).isoformat()
    except (TypeError, ValueError):
        raise Refused(f"{name} is a date, as 2025-10-01, 2025-10 or 2025, not {value!r}") from None


@dataclass
class Narrowing:
    """What a call narrows the results to besides its players and mode: a calendar year, a time window (since and
    until, each day included), regions (their codes and event_ids), and the events an event name means, as the
    conditions on a result (where) and the words its scope says them in (said)."""
    year: int | None = None
    since: str | None = None
    until: str | None = None
    found: "Matched | None" = None
    region: tuple | None = None

    def where(self, alias="r"):
        out = [f"substr({alias}.start_date, 1, 4) = '{self.year}'"] if self.year else []
        out += [f"{alias}.start_date >= '{self.since}'"] if self.since else []
        out += [f"{alias}.start_date <= '{self.until}'"] if self.until else []
        # The + keeps SQLite from looking each of a region's events up first: with two regions, a ranking then took over 30 s
        out += [f"+{alias}.event_id IN ({', '.join(quoted(e) for e in sorted(self.region[1])) or 'NULL'})"] if self.region else []
        return out + ([f"{alias}.event_id IN ({in_ids(self.found.events)})"] if self.found else [])

    @property
    def said(self):
        window = (f"from {self.since} to {self.until}" if self.since and self.until else
                  f"since {self.since}" if self.since else f"until {self.until}" if self.until else None)
        n = len(self.found.events) if self.found else 0
        return ([f"in {self.year}"] if self.year else []) + ([window] if window else []) + (
            [f"at the events of {joined([REGIONS[c] for c in self.region[0]])}"] if self.region else []) + (
            [f"at the event the name means" if n == 1 else f"at the {n} events the name means"] if self.found else [])

    @property
    def notes(self):
        """What an answer must say about the narrowing: a region counts only the events whose names name it."""
        return [f"region counts the {len(self.region[1])} events whose names name {joined([REGIONS[c] for c in self.region[0]])}: global"
                " events, such as Worlds and the BCX finals, are in no region. It's where the results were, not where a"
                " player is from. Say so."] if self.region else []

    def __bool__(self):
        return bool(self.year or self.since or self.until or self.found or self.region)


def narrowing(tools, year=None, since=None, until=None, event=None, region=None):
    """A call's Narrowing from its arguments, each checked as the model wrote it."""
    year = None if year is None else whole(year, "year")
    since = None if since is None else day(since, "since")
    until = None if until is None else day(until, "until", last=True)
    if since and until and since > until:
        raise Refused(f"since ({since}) is after until ({until}): the window would be empty")
    place = None if region is None else tools.events.regions(region)
    if region is not None and place is None:
        raise Refused(f"region is one of {', '.join(REGIONS)}, a name for one ('north america', 'oce'), or"
                      f" several with commas between them, not {region!r}")
    return Narrowing(year, since, until, None if event is None else match_events(tools, event), place)


def conditions(mode=None, narrow=None):
    """The conditions on a result r that a mode and a Narrowing make, and the scope they leave."""
    narrow = narrow or Narrowing()
    where = ([f"r.mode = '{mode}'"] if mode else []) + narrow.where("r")
    return where, f"{SCOPE}, {', '.join([mode or '1v1 and 2v2'] + narrow.said)}"


# event_results

def placed(event, rows):
    """An event's (placement, team_id, player_id, name) rows as (placement, names, player_ids): a 2v2 team on one
    row, a crew on one row (a crew battle has no team rows: the players on a placement are the crew), and otherwise
    a player a row."""
    groups = {}
    for placement, team, player, name in rows:
        if event.get("format") == "crew_battle":
            key = (placement,)
        else:
            key = (placement, "team", team) if team is not None else (placement, "player", player)
        groups.setdefault(key, []).append((name, player))
    return [(key[0], " / ".join(n for n, _ in members), [p for _, p in members]) for key, members in groups.items()]


def event_results(query, tools, event, top=1):
    top = whole(top, "top")
    found = match_events(tools, event, several=True)
    if not found.usable:
        return unanswered("event_results", found, query)
    events = found.events  # the closest tournament first for a name that matches several; else in time
    if found.status == "confident":
        events = sorted(events, key=lambda e: (e["start_date"] or "", e["counts_as"] or ""))
    info = {e: rest for e, *rest in query.rows(
        f"SELECT event_id, note, bracket_url, competition_key FROM v_events WHERE event_id IN ({in_ids(events)})")}
    rows = {}
    for e, *row in query.rows(
            "SELECT r.event_id, r.placement, r.team_id, r.player_id, p.name FROM v_results r"
            f" JOIN players p ON p.player_id = r.player_id WHERE r.event_id IN ({in_ids(events)})"
            f" AND r.placement <= {top} ORDER BY r.placement, p.name"):
        rows.setdefault(e, []).append(row)
    phases = {}
    for e in events:
        phases.setdefault(info[e["event_id"]][2], []).append(e)
    notes, placements, tied = list(found.notes), [], False
    for competition in phases.values():
        if len(competition) > 1:
            notes.append(f"{' and '.join(label(e) for e in competition)} are phases of one competition: each player's"
                         " result counts once, at the last phase they reached.")
    for e in events:
        sides = placed(e, rows.get(e["event_id"], []))
        if e.get("status"):
            notes.append(status_note(e, info[e["event_id"]][0]))
        elif e["counts_as"] is None:
            notes.append(f"{label(e)} counts as neither 1v1 nor 2v2, so its placements aren't results here. v_entries"
                         " has them.")
        elif not sides and len(phases[info[e["event_id"]][2]]) == 1:
            notes.append(f"{label(e)} has no placements in the data.")
        tied |= e.get("format") != "crew_battle" and len({s[0] for s in sides}) < len(sides)
        placements += [[e["name"], e["start_date"], mode_label(e), *side] for side in sides]
    if any(e.get("format") == "crew_battle" and e["event_id"] in rows for e in events):
        notes.append("A crew battle's placement is the crew's: a team result, which counts as 1v1.")
    if tied:
        notes.append("Rows on the same placement in one event are tied there: give them the same place.")
    if {"1v1", "2v2"} <= {e["counts_as"] for e in events}:  # qwen3:30b gave BCX 2022's 1v1 bracket alone (q10), and
        # the Midseason Championship 2026's 1v1 winner alone (q19)
        notes.append("The name covers both a 1v1 and a 2v2 event: answer for both, or say which one the answer is"
                     " about.")
    links = len(events) <= LINKS_AT_MOST
    ids = len(events) <= IDS_IN_SQL  # an event_id for any SQL that follows, as resolve_event gives IDs for so few
    if not ids:
        notes.append(f"For SQL on these {len(events)} events, use resolve_event's sql condition for {event!r}: their"
                     " IDs are too many to list.")
    listed = [[e["name"], *([e["event_id"]] if ids else []), e["start_date"], mode_label(e), e.get("status")]
              + ([info[e["event_id"]][1]] if links else []) for e in events]
    what = "each event's winners" if top == 1 else f"each event's top {top}: everyone placed {top} or better"
    return observation("event_results", SCOPE, notes, [
        table("the events the name means", ["event", *(["event_id"] if ids else []), "date", "mode", "status"]
              + (["bracket_url"] if links else []), listed),
        table(f"{what}, a team's players together", ["event", "date", "mode", "placement", "players", "player_ids"],
              placements, optional=True)], query.ran, event=found.about)


# player_results

def event_name(tournament, event):
    return f"{tournament} / {event}" if event else tournament


def set_event(tournament, event):
    """A set's event as a list of sets names it: the tournament, with its event's name only when that says more than
    the mode ('Brawlhalla World Championship Expo 2022', not '... / 1v1'; 'DreamHack Atlanta 2019 / Brawlhalla World
    Championship 1v1'). Live, an answer named each set by its date alone (docs/web-app-testing-notes.md, finding 2)."""
    return tournament if not event or GENERIC_EVENT.fullmatch(event.strip()) else event_name(tournament, event)


def first_and_latest(rows, when):
    """(which, row) for the rows first and latest in time, of rows in time order (`when` gives a row's time). Every
    row sharing the first time is first, and likewise the latest. Rows that all share one time are each 'only'."""
    if not rows:
        return []
    first = [r for r in rows if when(r) == when(rows[0])]
    latest = [r for r in rows if when(r) == when(rows[-1])]
    if when(rows[0]) == when(rows[-1]):
        return [("only", r) for r in first]
    return [("first", r) for r in first] + [("latest", r) for r in latest]


def both(column, values):
    """A summary column over both modes: the better of their best placements, or the sum of a count."""
    if column == "best":
        return min((v for v in values if v is not None), default=None)
    return sum(values)


def yes_or_no(value, name):
    """A true or false argument, as a model may write it."""
    word = str(value).strip().casefold()
    if word not in ("true", "false", "yes", "no", "1", "0"):
        raise Refused(f"{name} is true or false, not {value!r}")
    return word in ("true", "yes", "1")


DQS_NAMED = 5
# A general profile doesn't mention DQs (the user, 2026-12-30)
ONLY_IF_ASKED = ("Leave DQs and no-shows out of the answer unless the question is about them, or the answer names one of"
                 " those placements.")
LAST_SETS_BUDGET = 3000  # tokens of last_sets' rows, the newest kept: its notes fit beside them in TOKEN_BUDGET


def last_set_dqs(query, player):
    """{competition_key: whether the player's last set there was a DQ they lost}, for the tournaments with sets stored
    (None for a forfeit whose winner isn't reported). That is a DQ from the tournament, whether it's a no-show or they had played (decided 2026-12-27)."""
    return dict(query.rows(
        "SELECT competition_key, dqd FROM (SELECT COALESCE(e.competition_id, e.event_id) AS competition_key,"
        " CASE WHEN m.is_no_contest = 0 THEN 0 ELSE m.reported_winner_side <> mp.side END AS dqd, ROW_NUMBER() OVER ("
        "PARTITION BY COALESCE(e.competition_id, e.event_id) ORDER BY m.start_time DESC) AS n"
        " FROM players i JOIN match_players mp ON mp.player_id = i.player_id JOIN matches m ON m.match_id = mp.match_id"
        f" JOIN events e ON e.event_id = m.event_id WHERE i.canonical_id = {player}) WHERE n = 1"))


def player_results(query, tools, player_id, top=None, mode=None, year=None, event=None, since=None, until=None,
                   region=None, played_only=False):
    """A no-show (v_no_shows) has a placement like any other result. Live, "not including DQs" listed four of Boomie's
    as played (2026-12-26), so they're counted in a column of their own, and played_only leaves them out. A DQ after
    playing is marked too: asked if Phazon DQ'd at an event they had played at first, models saw that v_no_shows didn't
    have it and said no (2026-12-27)."""
    player, name, given = person(tools, player_id)
    top = None if top is None else whole(top, "top")
    mode = None if mode is None else one_mode(mode)
    narrow = narrowing(tools, year, since, until, event, region)
    found = narrow.found
    if found and not found.usable:
        return unanswered("player_results", found, query)
    where, scope = conditions(mode, narrow)
    where = " AND ".join([f"r.player_id = {player}"] + ([f"r.placement <= {top}"] if top else []) + where)
    played_only = yes_or_no(played_only, "played_only")
    missed = {event for event, in query.rows(f"SELECT r.event_id FROM v_results r WHERE {where} AND r.event_id IN"
                                             f" (SELECT event_id FROM v_no_shows WHERE player_id = {player})")}
    if played_only and missed:
        where += f" AND r.event_id NOT IN ({', '.join(quoted(e) for e in sorted(missed))})"
    shown = [(column, sql) for column, sql, fixed in COUNTS if not fixed(top)]
    counted = {m: figures for m, *figures in query.rows(  # the shown counts, then the crew battles
        f"SELECT r.mode, {', '.join(sql for _, sql in shown)}, SUM(r.format = 'crew_battle')"
        f" FROM v_results r WHERE {where} GROUP BY r.mode")}
    listed = query.rows(
        "SELECT r.start_date, r.tournament_name, r.event_name, r.mode, r.format, r.placement, r.start_time, r.event_id,"
        f" r.competition_key FROM v_results r WHERE {where} ORDER BY r.start_time, r.mode")
    ended = last_set_dqs(query, player)
    left = {r[7] for r in listed if ended.get(r[8]) and r[7] not in missed}  # DQ'd after playing
    every = dict(query.rows(f"SELECT r.mode, COUNT(*) FROM v_results r WHERE r.player_id = {player} GROUP BY r.mode"))
    notes = (found.notes + status_notes(query, found.events) if found else []) + narrow.notes
    if given != player:
        notes.append(merged(given, player, name))
    modes = [mode] if mode else ["1v1", "2v2"]  # a mode has its row even with nothing in it: a 0 to read, not a gap
    nothing = [None if column == "best" else 0 for column, _ in shown]
    summary = [[name, m, *(counted[m][:-1] if m in counted else nothing)] for m in modes]
    if not mode:
        summary.append([name, "1v1 and 2v2", *(both(column, [row[2 + i] for row in summary])
                                               for i, (column, _) in enumerate(shown))])
    split = ", ".join(f"{n} in {m}" for m, n in sorted(every.items()))
    if not listed:
        notes.append(f"{name} has no official 1v1 or 2v2 results in the data." if not every else
                     f"None of {name}'s {sum(every.values())} official results ({split}) is among these: the count is 0,"
                     " which isn't the same as never having played.")
    elif top or mode or narrow:  # what the counts leave out, so a 0 isn't read as never having played
        total = sum(every.values())
        notes.append(f"{name} has {total} official result{'' if total == 1 else 's'} in all ({split}): the counts here"
                     f" are only {narrowed(top, mode, narrow)}.")
    if missed:
        n, one = len(missed), len(missed) == 1
        what = (f"{n} no-show{'' if one else 's'} (DQs), where {name} was placed without playing a set, every set being a DQ"
                " or a forfeit")
        # Over a whole record the note gives no count: with one, "boomie stats" ended on five no-shows (2026-12-30)
        notes.append(f"Left out: {what}. Say so." if played_only else
                     (f"These include {what}: the no_shows column marks {'it' if one else 'them'}." if found else
                      "The no_shows column marks the placements given without playing a set, every set a DQ or a forfeit.")
                     + f" {ONLY_IF_ASKED} If the question leaves DQs out, call this again with played_only=true.")
    elif played_only:
        notes.append(f"{name} has no no-shows (DQs) among these: they played at least a set at each, where the data has sets.")
    if left and not found:
        notes.append("The dqd_after_playing column marks the events they played at and were then DQ'd from: their last set"
                     f" there was a DQ they lost. Those are DQs, but not no-shows. {ONLY_IF_ASKED}")
    elif left:
        named = [f"{event_name(r[1], r[2])} ({r[3]})" for r in listed if r[7] in left]
        some = joined(named[-DQS_NAMED:]) + (f", the latest {DQS_NAMED} of them" if len(named) > DQS_NAMED else "")
        notes.append(f"{name} played at {some}, and was then DQ'd: their last set there was a DQ they lost. So they did DQ"
                     f" from {'that event' if len(left) == 1 else f'those {len(left)} events'}, though it isn't a no-show"
                     " (the dqd_after_playing column).")
    elif found and listed and not missed and all(ended.get(r[8]) == 0 for r in listed):
        notes.append(f"{name} didn't DQ from {'this event' if len(listed) == 1 else 'any of these events'}: their last set"
                     " there wasn't a DQ they lost.")
    crews = sum(figures[-1] or 0 for figures in counted.values())
    if crews:
        notes.append(f"{crews} of the 1v1 {cut(top)} {'is a crew battle: a team result' if crews == 1 else 'are crew battles: team results'},"
                     " counted as 1v1.")
    ends = [[which, m, r[0], event_name(r[1], r[2]), r[5]] for m in modes
            for which, r in first_and_latest([r for r in listed if r[3] == m], lambda r: r[6])]
    marks = [(column, events) for column, events in (  # a column comes only with something to mark
        ("no_shows", set() if played_only else missed), ("dqd_after_playing", left)) if events]
    each = [[r[0], event_name(r[1], r[2]), f"{r[3]} (crew battle)" if r[4] == "crew_battle" else r[3], r[5],
             *(int(r[7] in events) for _, events in marks)] for r in listed]
    tally, bests = [], []  # the whole record's: how often each placement happened, and where the best was
    if top is None and listed:
        times = [Counter((r[3], r[5]) for r in listed if r[7] in events) for _, events in marks]
        tally = [[*at, n, *(t[at] for t in times)]
                 for at, n in sorted(Counter((r[3], r[5]) for r in listed).items())]
        for m in modes:
            placed = [r for r in listed if r[3] == m]
            best = min((r[5] for r in placed), default=None)
            at = [r for r in reversed(placed) if r[5] == best]
            bests += [[m, best, r[0], event_name(r[1], r[2])] for r in at[:BEST_LISTED]]
            if len(at) > BEST_LISTED:
                notes.append(f"{name} placed {ordinal(best)} {len(at)} times in {m}: the latest {BEST_LISTED} are listed"
                             " at the best placement.")
    return observation("player_results", scope, notes, [
        table(f"{name}'s {cut(top)}, counted by mode",
              ["player", "mode", *(counted_as(top) if column == "results" else column for column, _ in shown)], summary),
        table("the first and the latest of them in each mode", ["which", "mode", "date", "event", "placement"], ends)
        if ends else None,
        table("how many times each placement happened, by mode: counted, so don't count the list's rows",
              ["mode", "placement", "times", *(column for column, _ in marks)], tally) if tally else None,
        table("the results at the best placement in each mode, newest first, ties included",
              ["mode", "placement", "date", "event"], bests) if bests else None,
        table("each of them, oldest first", ["date", "event", "mode", "placement", *(column for column, _ in marks)],
              each, optional=True)
        if each else None], query.ran, player={"player_id": player, "name": name}, event=found and found.about)


# team_results

def team_results(query, tools, player_id, partner_id=None, mode=None, year=None, event=None, since=None, until=None,
                 region=None):
    if mode is not None and one_mode(mode) != "2v2":
        raise Refused("team_results counts 2v2 partners only: for two players' 1v1 record against each other use"
                      " head_to_head, and for a player's 1v1 results player_results")
    player, name, given = person(tools, player_id)
    partner, other, given_partner = person(tools, partner_id, "partner_id") if partner_id is not None else (None, None, None)
    if partner == player:
        raise Refused(f"player_id and partner_id are both {name}: pass the two players' player_ids, or leave partner_id"
                      " out for every partner")
    narrow = narrowing(tools, year, since, until, event, region)
    found = narrow.found
    if found and not found.usable:
        return unanswered("team_results", found, query)
    where = [f"t.player_id = {player}"] + ([f"t.partner_id = {partner}"] if partner else []) + narrow.where("t")
    scope, cond = f"{SCOPE}, {', '.join(['2v2'] + narrow.said)}", " AND ".join(where)
    here = " here" if narrow else ""
    notes = (found.notes + status_notes(query, found.events) if found else []) + narrow.notes + [
        note for note in (merged(given, player, name), partner and merged(given_partner, partner, other)) if note]
    counts = "COUNT(*), SUM(t.placement = 1), SUM(t.placement <= 3), SUM(t.placement <= 8), MIN(t.placement)"
    about = {"player": {"player_id": player, "name": name}, "event": found and found.about}
    if partner is None:
        partners = query.rows(f"SELECT p.name, t.partner_id, {counts} FROM v_team_results t JOIN players p ON"
                              f" p.player_id = t.partner_id WHERE {cond} GROUP BY t.partner_id ORDER BY 3 DESC, 7, p.name")
        results = sum(r[2] for r in partners)
        notes.append(f"{name} has {results} official 2v2 result{'' if results == 1 else 's'} with {len(partners)}"
                     f" partner{'' if len(partners) == 1 else 's'}{here}." if partners else
                     f"{name} has no official 2v2 results{here}.")
        if len(partners) > 1:  # "best teammate" was answered with the most frequent one (2026-12-30)
            order = lambda r: (r[6], -r[3], -r[4], -r[5], -r[2])  # noqa: E731  best finish, wins, medals, top 8s, events
            best = min(map(order, partners))
            top = joined([r[0] for r in partners if order(r) == best])
            count = lambda n, what: f"{n} {what}{'' if n == 1 else 's'}"  # noqa: E731
            notes.append(f"{name}'s best teammate by results is {top}: a best finish of {ordinal(best[0])}, with"
                         f" {count(-best[1], 'win')}, {count(-best[2], 'medal')} and {count(-best[3], 'top 8')} in"
                         f" {count(-best[4], 'event')}. For the best teammate, answer with that and say it's by best finish,"
                         " then wins, medals and top 8s. The table's order is by events together, which only shows whom"
                         " they played with the most.")
        return observation("team_results", scope, notes, [
            table(f"{name}'s 2v2 partners, the most events together first",
                  ["partner", "partner_id", "events", "wins", "medals", "top8s", "best"], partners, optional=True)
            if partners else None], query.ran, **about)
    together = query.rows(f"SELECT {counts} FROM v_team_results t WHERE {cond}")[0]
    listed = query.rows(f"SELECT t.start_date, t.tournament_name, t.event_name, t.placement FROM v_team_results t"
                        f" WHERE {cond} ORDER BY t.start_date, t.event_id")
    if not listed:
        notes.append(f"{name} and {other} have no official 2v2 results together{here}.")
    ends = [[which, r[0], event_name(r[1], r[2]), r[3]] for which, r in first_and_latest(listed, lambda r: r[0])]
    return observation("team_results", scope, notes, [
        table(f"{name} and {other}'s 2v2 results together", ["player", "partner", "events", "wins", "medals", "top8s",
                                                             "best"], [[name, other, *together]]) if listed else None,
        table("the first and the latest of them", ["which", "date", "event", "placement"], ends) if ends else None,
        table("each of them, oldest first", ["date", "event", "placement"],
              [[r[0], event_name(r[1], r[2]), r[3]] for r in listed], optional=True) if listed else None],
        query.ran, **about, partner={"player_id": partner, "name": other})


# head_to_head

def head_to_head(query, tools, player_id, opponent_id, mode=None, year=None, since=None, until=None, event=None,
                 region=None):
    mode = None if mode is None else one_mode(mode)
    player, name, given = person(tools, player_id)
    opponent, other, given_other = person(tools, opponent_id, "opponent_id")
    if player == opponent:
        raise Refused(f"player_id and opponent_id are both {name}: pass the two players' player_ids")
    narrow = narrowing(tools, year, since, until, event, region)
    if narrow.found and not narrow.found.usable:
        return unanswered("head_to_head", narrow.found, query)
    within = "".join(f" AND {c}" for c in narrow.where("s"))
    side = ("SELECT s.start_date, s.start_time, s.event_id, s.match_id, s.tournament_name, s.event_name, s.winner_name,"
            " s.winner_id, s.winner_games, s.loser_games, s.is_scored FROM v_sets_1v1 s"
            " WHERE s.winner_id = {} AND s.loser_id = {}" + within)
    listed = [] if mode == "2v2" else query.rows(  # each side alone: an OR reads every set
        f"{side.format(player, opponent)} UNION ALL {side.format(opponent, player)}"
        " ORDER BY start_date, start_time, event_id, match_id")
    if mode == "2v2":
        wins = losses = sets = unscored = 0
        games_won = games_lost = None
    elif narrow:  # the record of the sets in the window, as the view has no dates
        scored = [r for r in listed if r[10]]
        wins, sets = sum(r[7] == player for r in listed), len(listed)
        losses, unscored = sets - wins, sets - len(scored)
        games_won = sum(r[8] if r[7] == player else r[9] for r in scored) if scored else None
        games_lost = sum(r[9] if r[7] == player else r[8] for r in scored) if scored else None
    else:
        (wins, losses, sets, games_won, games_lost, unscored), = query.rows(
            "SELECT wins, losses, matches, games_won, games_lost, unscored_matches FROM v_head_to_head_1v1"
            f" WHERE player_id = {player} AND opponent_id = {opponent}") or [(0, 0, 0, None, None, 0)]
    (met, won), = [(0, 0)] if mode == "1v1" else query.rows(
        "SELECT COUNT(*), COALESCE(SUM(a.won), 0) FROM v_match_results a JOIN v_match_results b ON b.match_id = a.match_id"
        f" AND b.side <> a.side WHERE a.player_id = {player} AND b.player_id = {opponent} AND a.mode = '2v2'"
        + "".join(f" AND {c}" for c in narrow.where("a")))
    notes = [n for n in (merged(given, player, name), merged(given_other, opponent, other)) if n]
    notes += ((narrow.found.notes + status_notes(query, narrow.found.events)) if narrow.found else []) + narrow.notes
    here = f" {', '.join(narrow.said)}" if narrow else ""
    if not sets and mode != "2v2":
        notes.append(f"{name} and {other} have no counted 1v1 sets against each other at official events{here} (DQs,"
                     " forfeits and ties aren't counted).")
    if unscored:
        notes.append(f"{unscored} of the {sets} sets {'has' if unscored == 1 else 'have'} no recorded score, so the games"
                     f" leave {'it' if unscored == 1 else 'them'} out: say the record includes sets with no recorded score.")
    if sets:  # each record from both sides, so an answer can name whose it is (finding 24)
        notes.append(f"In 1v1, {name} won {wins} and lost {losses} of their {sets} set{'' if sets == 1 else 's'} against"
                     f" {other}; {other} won"
                     f" {losses} and lost {wins}.")
    if mode != "1v1":
        notes.append(f"In 2v2, {name} and {other} never met on opposite teams{here}." if not met else
                     f"In 2v2, {name}'s teams and {other}'s teams met in {met} set{'' if met == 1 else 's'}: {name}'s side"
                     f" won {won} and lost {met - won}, and {other}'s side won {met - won} and lost {won}."
                     + ("" if mode else " Those aren't in the 1v1 record."))
    if mode == "2v2":
        tables = [table(f"{name}'s teams against {other}'s teams in 2v2, in sets{here}",
                        ["player", "player_id", "opponent", "opponent_id", "wins", "losses", "sets"],
                        [[name, player, other, opponent, won, met - won, met]])]
    else:
        tables = [table(f"{name}'s 1v1 record against {other}, in sets{here}",
                        ["player", "player_id", "opponent", "opponent_id", "wins", "losses", "sets", "games_won",
                         "games_lost", "unscored_sets"],
                        [[name, player, other, opponent, wins, losses, sets, games_won, games_lost, unscored]]),
                  table("each 1v1 set between them, oldest first", ["event", "date", "winner", "winner_id",
                                                                    "winner_games", "loser_games"],
                        [[set_event(r[4], r[5]), r[0], *r[6:10]] for r in listed], optional=True) if listed else None]
    scope = SETS_SCOPE if mode != "2v2" else f"{SCOPE}, 2v2 sets between their teams; DQs, forfeits and ties left out"
    return observation("head_to_head", ", ".join([scope, *narrow.said]), notes, tables, query.ran,
                       player={"player_id": player, "name": name}, opponent={"player_id": opponent, "name": other},
                       event=narrow.found and narrow.found.about)


# team_head_to_head

def team_head_to_head(query, tools, player_id, partner_id, opponent_id, opponent_partner_id=None, year=None, since=None,
                      until=None, event=None, region=None):
    """One 2v2 team's record against another, in sets: each set with the first two players on one side and the other
    two on the other, DQs, forfeits and ties left out (v_match_results). Without opponent_partner_id, the sets against
    the opponent with any partner, each naming that partner. Live, "raydish and megd vs moni and animefan1266" got a
    1v1 head-to-head, or no tool and "they never met", though they met in the Autumn NA 2026 2v2 (2026-11-21)."""
    a, a_name, a_given = person(tools, player_id)
    b, b_name, b_given = person(tools, partner_id, "partner_id")
    c, c_name, c_given = person(tools, opponent_id, "opponent_id")
    d, d_name, d_given = (person(tools, opponent_partner_id, "opponent_partner_id") if opponent_partner_id is not None
                          else (None, None, None))
    if len({a, b, c} | ({d} if d else set())) < (4 if d else 3):
        raise Refused("player_id and partner_id are one team, opponent_id and opponent_partner_id the other: four"
                      " different players")
    narrow = narrowing(tools, year, since, until, event, region)
    if narrow.found and not narrow.found.usable:
        return unanswered("team_head_to_head", narrow.found, query)
    within = "".join(f" AND {condition}" for condition in narrow.where("a"))
    rows = query.rows(
        "SELECT a.start_date, a.start_time, a.match_id, e.tournament_name, e.event_name, a.won, a.games_won,"
        " a.games_lost, a.is_scored"
        + ("" if d else ", (SELECT o.player_id FROM v_match_results o WHERE o.match_id = a.match_id AND o.side = c.side"
                         " AND o.player_id <> c.player_id LIMIT 1)")
        + " FROM v_match_results a"
        f" JOIN v_match_results b ON b.match_id = a.match_id AND b.side = a.side AND b.player_id = {b}"
        f" JOIN v_match_results c ON c.match_id = a.match_id AND c.side <> a.side AND c.player_id = {c}"
        + (f" JOIN v_match_results d ON d.match_id = a.match_id AND d.side = c.side AND d.player_id = {d}" if d else "")
        + f" JOIN events e ON e.event_id = a.event_id WHERE a.player_id = {a} AND a.mode = '2v2'{within}"
        " ORDER BY a.start_date, a.start_time, a.match_id")
    partners = {} if d else dict(query.rows(
        "SELECT player_id, name FROM players WHERE player_id IN"
        f" ({', '.join(str(r[9]) for r in rows if r[9] is not None) or 'NULL'})"))
    team, other = f"{a_name} and {b_name}", f"{c_name} and {d_name}" if d else f"{c_name}, with any partner"
    sets, wins = len(rows), sum(r[5] for r in rows)
    scored = [r for r in rows if r[8]]
    unscored = sets - len(scored)
    games_won = sum(r[6] for r in scored) if scored else None
    games_lost = sum(r[7] for r in scored) if scored else None
    notes = [n for n in (merged(a_given, a, a_name), merged(b_given, b, b_name), merged(c_given, c, c_name),
                         d and merged(d_given, d, d_name)) if n]
    notes += ((narrow.found.notes + status_notes(query, narrow.found.events)) if narrow.found else []) + narrow.notes
    here = f" {', '.join(narrow.said)}" if narrow else ""
    if not sets:
        notes.append(f"{team} never met {other} at official events{here}, with each pair on its own side of a 2v2 set"
                     " (DQs, forfeits and ties aren't counted).")
    else:  # from both sides, so an answer can name whose record it is
        notes.append(f"In 2v2, {team} won {wins} and lost {sets - wins} of their {sets} set{'' if sets == 1 else 's'}"
                     f" against {other}; {c_name if not d else other} won {sets - wins} and lost {wins}.")
    if unscored:
        notes.append(f"{unscored} of the {sets} sets {'has' if unscored == 1 else 'have'} no recorded score, so the games"
                     f" leave {'it' if unscored == 1 else 'them'} out: say the record includes sets with no recorded score.")
    record = table(f"{team}'s 2v2 record against {other}, in sets{here}",
                   ["team", "player_ids", "opponents", "opponent_ids", "wins", "losses", "sets", "games_won",
                    "games_lost", "unscored_sets"],
                   [[team, [a, b], other, [c, d] if d else [c], wins, sets - wins, sets, games_won, games_lost, unscored]])
    each = table("each 2v2 set between them, oldest first",
                 ["event", "date", "winner", "team_games", "opponent_games"]
                 + ([] if d else ["opponent_partner", "opponent_partner_id"]),
                 [[set_event(r[3], r[4]), r[0], team if r[5] else (other if d else f"{c_name} and {partners.get(r[9])}"),
                   r[6], r[7]] + ([] if d else [partners.get(r[9]), r[9]]) for r in rows],
                 optional=True) if rows else None
    scope = ", ".join([f"{SCOPE}, 2v2 sets between the two teams; DQs, forfeits and ties left out", *narrow.said])
    return observation("team_head_to_head", scope, notes, [record, each], query.ran,
                       player={"player_id": a, "name": a_name}, partner={"player_id": b, "name": b_name},
                       opponent={"player_id": c, "name": c_name},
                       opponent_partner=d and {"player_id": d, "name": d_name}, event=narrow.found and narrow.found.about)


def team_opponents(query, tools, player_id, partner_id, by=None, top=5, mode=None, min_sets=None, side=None, of=None,
                   year=None, since=None, until=None, event=None, region=None):
    """rank_pairs with partner_id: the teams one duo faced in 2v2, by the sets between them, or by the duo's record or
    win rate against them, with no minimum unless min_sets gives one (the rule for a player's own records)."""
    if str(of or "opponents").strip().lower() not in ("opponents", "opponent", "rivals"):
        raise Refused("partner_id ranks the teams a duo faced (of='opponents'); for a player's partners, leave partner_id"
                      " out")
    if mode is not None and one_mode(mode) != "2v2":
        raise Refused("a team plays 2v2: pass mode 2v2 or leave it out")
    if side is not None and str(side).strip().lower() not in ("player", "own", "theirs"):
        raise Refused("a team's opposing teams are ranked from the team's side: leave side out")
    word = str(by or "").strip().lower()
    rate = word in ("rate", "win rate", "winrate", "win_rate", "best record")
    record = rate or word in ("record", "records", "wins")
    if by is not None and not record and word not in ("sets", "meetings", "matches", "played", "most"):
        raise Refused(f"a team's opposing teams are ranked by the sets between them, or by 'record' or 'rate', not {by!r}")
    top = whole(top, "top")
    least = None if min_sets is None else whole(min_sets, "min_sets")
    a, a_name, a_given = person(tools, player_id)
    b, b_name, b_given = person(tools, partner_id, "partner_id")
    if a == b:
        raise Refused(f"player_id and partner_id are both {a_name}: pass the two players of the team")
    narrow = narrowing(tools, year, since, until, event, region)
    if narrow.found and not narrow.found.usable:
        return unanswered("rank_pairs", narrow.found, query)
    within = "".join(f" AND {condition}" for condition in narrow.where("t"))
    ranked = (f"WITH sets AS (SELECT t.match_id, t.side, t.won FROM v_match_results t JOIN v_match_results p"
              f" ON p.match_id = t.match_id AND p.side = t.side AND p.player_id = {b}"
              f" WHERE t.player_id = {a} AND t.mode = '2v2'{within}),"
              " faced AS (SELECT s.match_id, s.won, MIN(o.player_id) AS a, MAX(o.player_id) AS b, COUNT(*) AS players"
              " FROM sets s JOIN v_match_results o ON o.match_id = s.match_id AND o.side <> s.side"
              " GROUP BY s.match_id, s.won),"
              " pairs AS (SELECT a, b, COUNT(*) AS n, SUM(won) AS w FROM faced WHERE players = 2 GROUP BY a, b)")
    order = "1.0 * w / n DESC, n DESC" if rate else "w DESC, n - w ASC" if record else "n DESC"
    rows = query.rows(
        f"{ranked}, ranked AS (SELECT *, RANK() OVER (ORDER BY {order}) AS rank FROM pairs"
        f"{f' WHERE n >= {least}' if least else ''})"
        " SELECT ranked.rank, pa.name, ranked.a, pb.name, ranked.b, ranked.n, ranked.w, ranked.n - ranked.w"
        + (", ROUND(1.0 * ranked.w / ranked.n, 3)" if rate else "") +
        " FROM ranked JOIN players pa ON pa.player_id = ranked.a JOIN players pb ON pb.player_id = ranked.b"
        f" WHERE ranked.rank <= {top} ORDER BY ranked.rank, pa.name, pb.name")
    team = f"{a_name} and {b_name}"
    listed, left = ties([[r[0], f"{r[1]} and {r[3]}", [r[2], r[4]], *r[5:]] for r in rows])
    notes = [n for n in (merged(a_given, a, a_name), merged(b_given, b, b_name)) if n]
    notes += ((narrow.found.notes + status_notes(query, narrow.found.events)) if narrow.found else []) + narrow.notes
    notes.append(f"Each row is a team that faced {team} in 2v2, with {team}'s wins against it (team_wins) and its wins"
                 f" against {team} (opponent_wins); DQs, forfeits and ties are left out.")
    scope = ", ".join([f"{SCOPE}, 2v2 sets against {team}", *narrow.said])
    if not rows:
        notes.append(f"{team} faced no team here ({scope})" + (f" in at least {least} sets, the minimum" if least else "")
                     + ", so the ranking is empty.")
        if least:
            notes += most_between(query, ranked, None, "sets")
    if left:
        notes.append(f"Past {RANKED_AT_MOST} rows a tie isn't split, so {sum(len(g) for g in left)} more teams are"
                     " counted but not listed: ask for fewer ranks, or narrow the question.")
    if len({row[0] for row in listed}) < len(listed):
        notes.append("Teams on the same rank are tied: give them the same place.")
    measure = (f"by {team}'s win rate against them, then the most sets" if rate else
               f"by {team}'s wins against them, then the fewest losses" if record else "the most sets first")
    columns = ["rank", "opponents", "opponent_ids", "sets", "team_wins", "opponent_wins"] + (["win_rate"] if rate else [])
    return observation("rank_pairs", scope, notes,
                       [table(f"the teams {team} faced, {measure}, everyone ranked {ordinal(top)} or better", columns,
                              listed) if listed else None], query.ran,
                       player={"player_id": a, "name": a_name}, partner={"player_id": b, "name": b_name},
                       event=narrow.found and narrow.found.about)


# rank_players

def one_by(value):
    """A by argument as one of BY, as a model may write them ('titles', 'top 8s')."""
    word = re.sub(r"[^a-z0-9]", "", value.lower()) if isinstance(value, str) else ""
    by = next((by for by, words in BY_WORDS.items() if word in words), None)
    if by is None:
        raise Refused(f"by is {', '.join(map(repr, list(BY)[:-1]))} or {list(BY)[-1]!r}, not {value!r}")
    return by


def tie_groups(rows):
    """Ranked rows (rank first, in rank order) as their tie groups, in order."""
    groups = []
    for row in rows:
        if groups and groups[-1][0][0] == row[0]:
            groups[-1].append(row)
        else:
            groups.append([row])
    return groups


ANY_WIN = {"any", "anything", "all", "ever", "yes", "true", "event", "events", "an event", "any event",
           "official events", "a title", "titles"}  # never_won: an official win anywhere


def unusual_place(placement):
    """The note for a placement brackets don't give, with the nearest ones they do, or None."""
    if placement in USUAL_PLACES or placement > USUAL_PLACES[-1]:
        return None
    near = min(USUAL_PLACES, key=lambda p: (abs(p - placement), p))
    return (f"Brackets rarely place anyone exactly {ordinal(placement)}: ties share {ordinal(near)}, the nearest usual"
            f" place. Call again with placement={near}, and give both, saying which is which.")


def rank_players(query, tools, by=None, top=5, mode=None, year=None, event=None, since=None, until=None, region=None,
                 never_won=None, placement=None):
    """Players ranked by their wins, medals or top 8s, or, with placement, by how often they placed exactly there. Live,
    27 of 45 questions in a day asked for the most 17ths, 33rds or 7ths (2026-12-26), which only hand-written SQL could
    count: it cut ties at five rows and had no region to filter on."""
    if by is None and placement is None:
        raise Refused("rank_players needs by ('wins', 'medals', 'top8s', 'top16s' or 'top32s') or placement (an exact place, such as 17)")
    if placement is not None:  # the exact place decides, whatever by says beside it
        placement = whole(int(m[1]) if isinstance(placement, str) and (
            m := re.fullmatch(r"\s*(\d+)\s*(?:st|nd|rd|th)s?\s*", placement, re.I)) else placement, "placement")
        by, kept, counted_what = f"placed {ordinal(placement)}", f"r.placement = {placement}", f"{ordinal(placement)} places"
    else:
        by = one_by(by)
        kept, counted_what = f"r.placement <= {BY[by]}", CUTS[BY[by]]
    top = whole(top, "top")
    mode = None if mode is None else one_mode(mode)
    narrow = narrowing(tools, year, since, until, event, region)
    found = narrow.found
    if found and not found.usable:
        return unanswered("rank_players", found, query)
    where, scope = conditions(mode, narrow)
    condition = None  # never_won: the players left out, who won an official event or the events a name means
    if never_won is not None:
        word = " ".join(str(never_won).split()).casefold()
        within = "" if not mode else f" AND w.mode = '{mode}'"
        if word in ANY_WIN or isinstance(never_won, bool):
            condition = f"an official event{f' in {mode}' if mode else ''}"
        else:
            won = match_events(tools, never_won, several=True)
            if not won.usable:
                return unanswered("rank_players", won, query)
            within += f" AND w.event_id IN ({in_ids(won.events)})"
            condition = f"at the events '{never_won}' means{f', in {mode}' if mode else ''}"
        where.append(f"r.player_id NOT IN (SELECT w.player_id FROM v_results w WHERE w.placement = 1{within})")
        scope += f", players who never won {condition}"
    # An event in two series (worlds, bcx) is named by one of them
    regional = query.rows("SELECT event_id, MAX(series) || ' ' || year FROM v_event_series WHERE regional = 1 AND"
                          f" event_id IN ({in_ids(found.events)}) GROUP BY event_id, year ORDER BY 2") if found else []
    counts = {by: "COUNT(*)"}  # each column after the player's, with how it's counted
    if not mode:
        counts.update({"1v1": "SUM(r.mode = '1v1')", "2v2": "SUM(r.mode = '2v2')"})
    if mode != "2v2":
        counts["crew battles"] = "SUM(r.format = 'crew_battle')"
    if regional:
        counts["at regional championships"] = f"SUM(r.event_id IN ({', '.join(quoted(e) for e, _ in regional)}))"
    rows = query.rows(
        f"WITH counted AS (SELECT r.player_id, {', '.join(f'{sql} AS c{i}' for i, sql in enumerate(counts.values()))}"
        f" FROM v_results r WHERE {' AND '.join([kept] + where)} GROUP BY r.player_id),"
        " ranked AS (SELECT *, RANK() OVER (ORDER BY c0 DESC) AS rank FROM counted)"
        f" SELECT ranked.rank, p.name, ranked.player_id, {', '.join(f'c{i}' for i in range(len(counts)))} FROM ranked"
        f" JOIN players p ON p.player_id = ranked.player_id WHERE ranked.rank <= {top} ORDER BY ranked.rank, p.name")
    listed, left = [], []  # whole tie groups: past RANKED_AT_MOST rows, a group is counted instead of listed
    for members in tie_groups(rows):
        if left or len(listed) + len(members) > RANKED_AT_MOST:
            left.append(members)
        else:
            listed += members
    notes = (found.notes + status_notes(query, found.events) if found else []) + narrow.notes
    if not rows:
        notes.append(f"No player has any {counted_what} here ({scope}), so the ranking is empty.")
    if left:
        counted = [f"{len(group)} tied at rank {group[0][0]} with {group[0][3]} {counted_what if placement else by} each" for group in left[:3]]
        below = sum(len(group) for group in left[3:])
        notes.append(f"Past {RANKED_AT_MOST} rows a tie isn't split, so these players are counted but not listed:"
                     f" {joined(counted)}{f', and {below} ranked below them' if below else ''}. Narrow the question (a"
                     " mode, a year, an event) or ask for fewer ranks to list them.")
    if len({row[0] for row in listed}) < len(listed):
        notes.append("Players on the same rank are tied: give them the same place.")
    if not mode and rows:
        notes.append(f"A tournament's 1v1 and 2v2 are separate events, and each counts: {counted_what} at both count"
                     " twice. Say so.")
    crews = 3 + list(counts).index("crew battles") if "crew battles" in counts else None
    if crews and any(row[crews] for row in listed):
        notes.append("The crew battles column counts each player's crew battles among these: a crew's placement is a team"
                     " result, counted as 1v1. They're already in the total: never add them to it. Say so.")
    unusual = placement and unusual_place(placement)
    if unusual:
        notes.insert(0, unusual)
    if regional:
        years = list(dict.fromkeys(y for _, y in regional))
        notes.append(f"{joined([repr(y) for y in years])} {'was' if len(years) == 1 else 'were each'} held as several"
                     f" regional championships, all counted here: 'at regional championships' counts each player's"
                     f" {counted_what if placement else by}"
                     " at them. Say whether your answer counts them.")
    return observation("rank_players", scope, notes, [
        table(f"players ranked by {counted_what}, everyone ranked {ordinal(top)} or better: ties all included",
              ["rank", "player", "player_id", *counts], listed)], query.ran, event=found and found.about)


# rank_pairs

PAIR_WORDS = {"opponents": {"opponents", "opponent", "rivals", "rival", "rivalries", "rivalry", "matchups", "versus", "vs"},
              "teammates": {"teammates", "teammate", "partners", "partner", "teams", "team", "duos", "duo"}}
PAIR_BY = {"events": "COUNT(*)", "wins": "SUM(t.placement = 1)", "medals": "SUM(t.placement <= 3)",
           "top8s": "SUM(t.placement <= 8)"}  # what teammates are ranked by; opponents by the sets between them


def one_of(value):
    """An of argument as 'opponents' or 'teammates', as a model may write them ('rivals', 'partners')."""
    word = re.sub(r"[^a-z]", "", value.lower()) if isinstance(value, str) else ""
    of = next((of for of, words in PAIR_WORDS.items() if word in words), None)
    if of is None:
        raise Refused(f"of is 'opponents' or 'teammates', not {value!r}")
    return of


def ties(rows):
    """Ranked rows (rank first) as (listed, left): whole tie groups, past RANKED_AT_MOST rows counted, not listed."""
    listed, left = [], []
    for members in tie_groups(rows):
        if left or len(listed) + len(members) > RANKED_AT_MOST:
            left.append(members)
        else:
            listed += members
    return listed, left


def rank_pairs(query, tools, of="opponents", by=None, top=5, mode=None, player_id=None, year=None, since=None,
               until=None, event=None, region=None, min_sets=None, side=None, partner_id=None):
    """Pairs of players ranked: opponents by the 1v1 sets between them, or for one player their 2v2 meetings too;
    teammates by their 2v2 events, wins, medals or top 8s together; with partner_id, the teams a duo faced in 2v2
    (team_opponents). Each pair once, every tie included."""
    if partner_id is not None:
        if player_id is None:
            raise Refused("partner_id needs player_id: the team's two players")
        return team_opponents(query, tools, player_id, partner_id, by, top, mode, min_sets, side, of, year, since,
                              until, event, region)
    of, top = one_of(of), whole(top, "top")
    least = None if min_sets is None else whole(min_sets, "min_sets")
    narrow = narrowing(tools, year, since, until, event, region)
    if narrow.found and not narrow.found.usable:
        return unanswered("rank_pairs", narrow.found, query)
    player, name, given = person(tools, player_id) if player_id is not None else (None, None, None)
    notes = ((narrow.found.notes + status_notes(query, narrow.found.events)) if narrow.found else []) + narrow.notes
    if given != player:
        notes.append(merged(given, player, name))
    if of == "opponents":
        mode = "1v1" if mode is None else one_mode(mode)
        word = str(by or "").strip().lower()
        rate = word in ("rate", "win rate", "winrate", "win_rate", "best record")
        record = rate or word in ("record", "records", "wins")
        against = str(side or "").strip().lower() in ("opponents", "opponent", "against", "them")
        if by is not None and not record and word not in ("sets", "meetings", "matches", "played", "most"):
            raise Refused(f"opponents are ranked by the sets between them, or with player_id by 'record' or 'rate', not"
                          f" {by!r}")
        if side is not None and not against and str(side).strip().lower() not in ("player", "own", "theirs"):
            raise Refused(f"side is 'player' (the player's own records, the default) or 'opponents' (the other players'"
                          f" records against the player), not {side!r}")
        if (record or against) and player is None:
            raise Refused("by='record' or 'rate', and side, rank one player's opponents: give player_id. For the pairs"
                          " with the most sets between them, leave by out")
        if rate and against and least is None:
            least = 5  # the decided rule for the best record against a player (q08). A player's own records take no
            # minimum the question doesn't set: volst has at most 4 sets with any one opponent (c19)
        if mode == "2v2" and player is None:  # live, "use mode 1v1" here led to two queries that timed out, then
            # an invented answer, for "which two teams have the most history in 2v2 sets" (2026-11-22)
            raise Refused("2v2 opponents are ranked for one player only: give player_id. Over every player the 2v2"
                          " meetings take more than a minute. For the most-played pairs of 2v2 teams, use run_sql on"
                          " v_match_results: group each match's side into a team (its two player_ids), then count the"
                          " sets between each pair of teams")
        within = "".join(f" AND {c}" for c in narrow.where("s"))
        if player is None:
            ranked = (f"WITH pairs AS (SELECT MIN(s.winner_id, s.loser_id) AS a, MAX(s.winner_id, s.loser_id) AS b,"
                      f" COUNT(*) AS n, SUM(s.winner_id < s.loser_id) AS a_wins FROM v_sets_1v1 s WHERE 1{within}"
                      " GROUP BY 1, 2)")
        elif mode == "1v1":
            ranked = (f"WITH sides AS (SELECT s.loser_id AS b, 1 AS won FROM v_sets_1v1 s WHERE s.winner_id = {player}"
                      f"{within} UNION ALL SELECT s.winner_id, 0 FROM v_sets_1v1 s WHERE s.loser_id = {player}{within}),"
                      f" pairs AS (SELECT {player} AS a, b, COUNT(*) AS n, SUM(won) AS a_wins FROM sides GROUP BY b)")
        else:
            met = "".join(f" AND {c}" for c in narrow.where("m"))
            ranked = ("WITH pairs AS (SELECT m.player_id AS a, o.player_id AS b, COUNT(*) AS n, SUM(m.won) AS a_wins"
                      " FROM v_match_results m JOIN v_match_results o ON o.match_id = m.match_id AND o.side <> m.side"
                      f" WHERE m.player_id = {player} AND m.mode = '2v2'{met} GROUP BY 2)")
        won, lost = ("n - a_wins", "a_wins") if against else ("a_wins", "n - a_wins")  # the side each row is from
        order = (f"1.0 * ({won}) / n DESC, n DESC" if rate else f"{won} DESC, {lost} ASC" if record else "n DESC")
        first = "pb.name, ranked.b" if against else "pa.name, ranked.a, pb.name, ranked.b"
        rows = query.rows(
            f"{ranked}, ranked AS (SELECT *, RANK() OVER (ORDER BY {order}) AS rank FROM pairs"
            f"{f' WHERE n >= {least}' if least else ''})"
            f" SELECT ranked.rank, {first}, ranked.n, {won}, {lost}"
            + (f", ROUND(1.0 * ({won}) / ranked.n, 3)" if rate else "") +
            " FROM ranked JOIN players pa ON pa.player_id = ranked.a JOIN players pb ON pb.player_id = ranked.b"
            f" WHERE ranked.rank <= {top} ORDER BY ranked.rank, pa.name, pb.name")
        what = "sets" if mode == "1v1" else "meetings"
        sided = [f"wins_vs_{name}", f"losses_vs_{name}"] if against else ["player_wins", "opponent_wins"]
        columns = ["rank", "player", "player_id"] + ([] if against else ["opponent", "opponent_id"]) + [what, *sided] + (
            ["win_rate"] if rate else [])
        measure = (f"the best win rate first, among those with at least {least} {what} between them" if rate else
                   "the most wins first, then the fewest losses" + (f", among those with at least {least} {what}" if least
                                                                     else ""))
        title = (f"records against {name}, each from its player's side, {measure}" if against else
                 f"{name}'s records against opponents, {measure}" if record else
                 f"{name}'s opponents, the most {what} first" if player else "pairs of opponents, the most sets first")
        if against:
            notes.append(f"side='opponents': each row is another player's record against {name}, from that player's"
                         f" side: wins_vs_{name} are their wins against {name} ({name}'s losses to them), and"
                         f" losses_vs_{name} their losses to {name}. Say how the answer reads the question"
                         + (", and the minimum." if least else "."))
        elif record:
            notes.append(f"by='{'rate' if rate else 'record'}' ranks {name}'s opponents by {name}'s"
                         f" {'win rate' if rate else 'wins'} against them"
                         + (f", among those with at least {least} {what} between them" if least else
                            ", with no minimum of sets") + ": say how the answer reads 'best record', and the minimum.")
        notes.append("Each pair is on one row, with each player's wins in their 1v1 sets against the other; DQs, forfeits"
                     " and ties are left out." if mode == "1v1" else
                     f"A meeting is a 2v2 set with {name} and the other player on opposite teams; player_wins are"
                     f" {name}'s side's wins.")
        scope = ", ".join([SETS_SCOPE if mode == "1v1" else f"{SCOPE}, 2v2 sets", *narrow.said])
    else:
        if mode is not None and one_mode(mode) != "2v2":
            raise Refused("teammates play 2v2 together: leave mode out")
        by = "events" if by is None else re.sub(r"[^a-z0-9]", "", str(by).lower()).replace("top8", "top8s").replace(
            "top8ss", "top8s")
        if by not in PAIR_BY:
            raise Refused(f"teammates are ranked by events, wins, medals or top8s, not {by!r}")
        where = ([f"t.player_id = {player}"] if player else ["t.player_id < t.partner_id"]) + narrow.where("t")
        rows = query.rows(
            "WITH pairs AS (SELECT t.player_id AS a, t.partner_id AS b, " + ", ".join(
                f"{sql} AS {column}" for column, sql in PAIR_BY.items()) +
            f" FROM v_team_results t WHERE {' AND '.join(where)} GROUP BY 1, 2),"
            f" ranked AS (SELECT *, RANK() OVER (ORDER BY {by} DESC) AS rank FROM pairs)"
            " SELECT ranked.rank, pa.name, ranked.a, pb.name, ranked.b, events, wins, medals, top8s FROM ranked"
            " JOIN players pa ON pa.player_id = ranked.a JOIN players pb ON pb.player_id = ranked.b"
            f" WHERE ranked.rank <= {top} ORDER BY ranked.rank, pa.name, pb.name")
        columns = ["rank", "player", "player_id", "partner", "partner_id", "events", "wins", "medals", "top8s"]
        title = f"{name}'s partners" if player else f"pairs of teammates, the most {by} together first"
        notes.append("Each pair is on one row, with their 2v2 results together: events, wins (1st places), medals (top"
                     " 3) and top 8s.")
        scope = ", ".join([f"{SCOPE}, 2v2", *narrow.said])
    listed, left = ties(rows)
    if not rows:
        notes.append(f"No pair has any here ({scope})" + (f" with at least {least} sets or meetings between them, the"
                     " minimum" if least else "") + ", so the ranking is empty.")
        if least and of == "opponents":
            notes += most_between(query, ranked, name, what)
    if left:
        notes.append(f"Past {RANKED_AT_MOST} rows a tie isn't split, so {sum(len(g) for g in left)} more pairs are"
                     " counted but not listed: ask for fewer ranks, or narrow the question.")
    if len({row[0] for row in listed}) < len(listed):
        notes.append("Pairs on the same rank are tied: give them the same place.")
    return observation("rank_pairs", scope, notes, [table(f"{title}, everyone ranked {ordinal(top)} or better", columns,
                                                          listed) if listed else None], query.ran,
                       player=player and {"player_id": player, "name": name}, event=narrow.found and narrow.found.about)


def most_between(query, ranked, name, what):
    """For a ranking a minimum emptied, the most sets or meetings any pair in it has, so the model can call again
    without the minimum: live, volst's best records came back empty under 5 sets, and the answers said he had no
    record against anyone (c19 turn 1, in every model of the 2026-11-21 comparison)."""
    found = query.rows(f"{ranked} SELECT pa.name, pb.name, pairs.n FROM pairs JOIN players pa ON pa.player_id = pairs.a"
                       " JOIN players pb ON pb.player_id = pairs.b ORDER BY pairs.n DESC, pb.name LIMIT 1")
    if not found:
        return []
    (a, b, n), = found
    pair = f"{name} with {b}" if name else f"{a} and {b}"
    return [f"The most {what} here is {n} ({pair}): if the question sets no minimum, call again without min_sets."]


# power_rankings

PR_REGIONS = {"na": "NA", "eu": "EU", "sa": "SA", "brz": "SA", "sea": "SEA", "mena": "MENA"}  # Brazil plays in SA


LOW_PLACE = 129  # power_rankings counts the ranked players who never placed better in the year before


def year_before(day):
    return f"{int(day[:4]) - 1}{day[4:]}"


def power_rankings(query, tools, region=None, mode="1v1", top=10, player_id=None):
    """The official Power Rankings in pr_snapshots: a region's top N in a mode, every region's without one, or with
    player_id each ranking the player is in.

    One date can't show the past. Live, "was there ever a PR'd player named diddy" got "never been ranked" from it, with
    an invented reason ("their best placement was 129th"), and "how long was sandstorm pr1" ran out of steps (2026-12-25).
    Points last about a year, fading, and come from placing well, beating high seeds or losing to someone who placed well
    (the user, 2026-12-26). The snapshot of 2026-11-17 fits: all 6,409 of its rankings are of players with a result in the
    mode in the year before it, and 98% of the players with one are ranked."""
    mode, top = one_mode(mode), whole(top, "top")
    code = None
    if region is not None:
        found = tools.events.region(region)
        code = PR_REGIONS.get(found[0]) if found else None
        if code is None:
            raise Refused(f"the Power Rankings' regions are NA, EU, SA (Brazil's too), SEA and MENA, not {region!r}")
    (as_of,), = query.rows("SELECT MAX(as_of) FROM pr_snapshots")
    columns = ["region", "mode", "rank", "player", "player_id", "points", "gold", "silver", "bronze", "top8", "top32"]
    select = ("SELECT pr.region, pr.mode, pr.power_ranking, pr.player_id, pr.points, pr.gold, pr.silver, pr.bronze,"
              f" pr.top8, pr.top32 FROM pr_snapshots pr WHERE pr.as_of = '{as_of}'")
    canonical, names = tools.resolver.canonical, tools.resolver.names
    about = {}
    if player_id is not None:
        player, name, given = person(tools, player_id)
        records = [pid for pid, c in canonical.items() if c == player]
        rows = query.rows(f"{select} AND pr.player_id IN ({', '.join(map(str, records))})"
                          " ORDER BY pr.mode, pr.power_ranking")
        about["player"] = {"player_id": player, "name": name}
        (low,), = query.rows(  # live, "was 129th enough to get a pr" got an invented no
            "SELECT COUNT(*) FROM (SELECT r.player_id, r.mode FROM v_results r WHERE r.start_date >="
            f" '{year_before(as_of)}' AND r.start_date <= '{as_of}' GROUP BY r.player_id, r.mode"
            f" HAVING MIN(r.placement) >= {LOW_PLACE}) b WHERE EXISTS (SELECT 1 FROM pr_snapshots pr JOIN players p"
            f" ON p.player_id = pr.player_id WHERE p.canonical_id = b.player_id AND pr.mode = b.mode AND pr.as_of = '{as_of}')")
        title = f"{name}'s Power Rankings"
        notes = [f"{name} isn't in the Power Rankings of {as_of}." if not rows else
                 f"{name} is ranked in {len(rows)} of the Power Rankings of {as_of}."]
        if not rows:
            (latest,), = query.rows("SELECT MAX(start_date) FROM v_results WHERE player_id ="
                                    f" {player} AND start_date <= '{as_of}'")
            if latest is None or latest < year_before(as_of):
                notes.append((f"{name}'s last official result before then was on {latest}" if latest else
                              f"{name} has no official result before then")
                             + ", and ranking points fade within about a year, so none would be left by that date. That says"
                             " nothing about whether they were ranked earlier.")
    else:
        rows = query.rows(f"{select} AND pr.mode = '{mode}' AND pr.power_ranking <= {top}"
                          + (f" AND pr.region = '{code}'" if code else "") + " ORDER BY pr.region, pr.power_ranking")
        title = f"the {mode} Power Rankings{f' of {code}' if code else ', each region'}, everyone ranked {ordinal(top)} or better"
        notes = [] if rows else [f"No player is ranked here ({mode}{f', {code}' if code else ''})."]
    notes.append(f"The data has no Power Rankings from before {as_of}. If the question asks whether someone was ever ranked,"
                 " when, or how long they were #1, open the answer with \"I can't tell from this data\": never with"
                 " yes, no, never or a length of time. No placement sets who is ranked, so give none as the reason."
                 + (f" A low one can be enough: {low:,} rankings here are of players whose best place in that mode in the year"
                    f" before was {ordinal(LOW_PLACE)} or lower." if player_id is not None and low else ""))
    notes.append("How points work, as players know it, not from this data: they come from placing well, beating high seeds"
                 " and losing to someone who placed well, and fade over about a year. Give it only if asked, and say so.")
    notes.append(f"These are the official Power Rankings as of {as_of}, the only snapshot: the Stats API's ranking by"
                 " points, region by region and mode by mode. Their gold, silver, bronze, top8 and top32 are the Stats"
                 " API's own counts behind the ranking, not this data's counts of official results: say so if you give"
                 " them.")
    listed = [[r[0], r[1], r[2], names.get(canonical.get(r[3], r[3])), canonical.get(r[3], r[3]), *r[4:]] for r in rows]
    return observation("power_rankings", f"official Power Rankings as of {as_of}", notes,
                       [table(title, columns, listed) if listed else None], query.ran, **about)


# upsets

def seeds_at(query, tools, events):
    """{(event_id, person's player_id): their initial seed at that event}, from the standings, for the events given
    (None: every event, read once and kept on tools: about 8 s). A person with two records at one event has the
    better seed. Records map to persons in memory (the resolver's canonical IDs), as a join would cost more."""
    if events is None and getattr(tools, "seeds", None) is not None:
        return tools.seeds
    within = "" if events is None else f" AND event_id IN ({', '.join(quoted(e) for e in sorted(events)) or 'NULL'})"
    canonical, out = tools.resolver.canonical, {}
    for event_id, pid, seed in query.rows("SELECT event_id, player_id, initial_seed FROM standings"
                                          f" WHERE initial_seed IS NOT NULL{within}"):
        key = (event_id, canonical.get(pid, pid))
        if key not in out or seed < out[key]:
            out[key] = seed
    if events is None:
        tools.seeds = out
    return out


def upsets(query, tools, mode="1v1", top=5, player_id=None, year=None, since=None, until=None, event=None, region=None):
    """Sets the lower seed won, the biggest seed difference first (the user's definition, 2026-11-21): the lower
    seed is the higher initial seed number at that event, from its standings; a set without both seeds isn't judged."""
    mode, top = one_mode(mode), whole(top, "top")
    narrow = narrowing(tools, year, since, until, event, region)
    if narrow.found and not narrow.found.usable:
        return unanswered("upsets", narrow.found, query)
    player, name, given = person(tools, player_id) if player_id is not None else (None, None, None)
    if mode == "2v2" and not (narrow.found or player):
        raise Refused("2v2 upsets need an event or a player_id: over every event the 2v2 sets take more than a minute")
    if mode == "1v1":
        within = "".join(f" AND {c}" for c in narrow.where("x")) + (f" AND x.winner_id = {player}" if player else "")
        sets = [(event_id, date, [(winner, wname)], [(loser, lname)], wg, lg) for event_id, date, winner, wname, loser,
                lname, wg, lg in query.rows(
                    "SELECT x.event_id, x.start_date, x.winner_id, x.winner_name, x.loser_id, x.loser_name, x.winner_games,"
                    f" x.loser_games FROM v_sets_1v1 x WHERE 1{within}")]
    else:
        within = "".join(f" AND {c}" for c in narrow.where("m"))
        mine = (f" AND m.match_id IN (SELECT match_id FROM v_match_results WHERE player_id = {player} AND mode = '2v2')"
                if player else "")
        sides = {}
        for match_id, event_id, date, side, pid, won in query.rows(
                "SELECT m.match_id, m.event_id, m.start_date, m.side, m.player_id, m.won FROM v_match_results m"
                f" WHERE m.mode = '2v2'{within}{mine}"):
            entry = sides.setdefault(match_id, {"event": event_id, "date": date, "won": {}, "lost": {}})
            entry["won" if won else "lost"].setdefault(side, []).append((pid, tools.resolver.names.get(pid)))
        sets = [(e["event"], e["date"], next(iter(e["won"].values())), next(iter(e["lost"].values())), None, None)
                for e in sides.values() if len(e["won"]) == 1 and len(e["lost"]) == 1]
        if player:  # the player's side won as the lower seed
            sets = [x for x in sets if any(pid == player for pid, _ in x[2])]
    seeds = seeds_at(query, tools, None if mode == "1v1" and not narrow and not player else {x[0] for x in sets})
    def seed(event_id, team):
        known = [seeds.get((event_id, pid)) for pid, _ in team]
        return min(known) if known and all(k is not None for k in known) else None
    judged, upset = 0, []
    for event_id, date, winners, losers, wg, lg in sets:
        ws, ls = seed(event_id, winners), seed(event_id, losers)
        if ws is None or ls is None:
            continue
        judged += 1
        if ws > ls:
            upset.append((ws - ls, event_id, date, winners, ws, losers, ls, wg, lg))
    upset.sort(key=lambda u: (-u[0], u[2] or "", u[1]))
    rows, rank, last = [], 0, None
    for i, (diff, event_id, date, winners, ws, losers, ls, wg, lg) in enumerate(upset, 1):
        rank = i if diff != last else rank
        last = diff
        if rank > top:
            break
        rows.append([rank, tools.events.events.get(event_id, {}).get("name", event_id), date,
                     " / ".join(n or str(p) for p, n in winners), [p for p, _ in winners] if mode == "2v2" else winners[0][0],
                     ws, " / ".join(n or str(p) for p, n in losers), [p for p, _ in losers] if mode == "2v2" else losers[0][0],
                     ls, diff, wg, lg])
    listed, left = ties(rows)
    notes = ((narrow.found.notes + status_notes(query, narrow.found.events)) if narrow.found else []) + narrow.notes
    if given != player:
        notes.append(merged(given, player, name))
    notes.append(f"An upset is a set the lower seed won: the higher initial seed number at that event, from its"
                 f" standings; the biggest has the largest seed difference. Of the {len(sets)} {mode} sets here,"
                 f" {judged} had both seeds and {len(upset)} were upsets; a set without both seeds isn't judged. Say"
                 " so, and give each upset's seeds.")
    if left:
        notes.append(f"Past {RANKED_AT_MOST} rows a tie isn't split, so {sum(len(g) for g in left)} more upsets are counted"
                     " but not listed.")
    if len({row[0] for row in listed}) < len(listed):
        notes.append("Upsets on the same rank are tied: give them the same place.")
    title = (f"{name}'s upset wins, the biggest seed difference first" if player else
             "upsets, the biggest seed difference first") + f", everyone ranked {ordinal(top)} or better"
    columns = ["rank", "event", "date", "winner", "winner_id", "winner_seed", "loser", "loser_id", "loser_seed",
               "seed_difference", "winner_games", "loser_games"]
    return observation("upsets", ", ".join([SETS_SCOPE if mode == "1v1" else f"{SCOPE}, 2v2 sets", *narrow.said]), notes,
                       [table(title, columns, listed) if listed else None], query.ran,
                       player=player and {"player_id": player, "name": name}, event=narrow.found and narrow.found.about)


# player_sets

def sets_of(query, tools, player, mode, narrow):
    """A player's sets in one mode, from their side, oldest first: [event, date, opponents, opponent IDs (one, or a 2v2
    team's list), won or lost, games won, games lost], and in 2v2 the partner."""
    names = tools.resolver.names
    if mode == "1v1":
        within = "".join(f" AND {c}" for c in narrow.where("s"))
        side = ("SELECT s.start_date, s.start_time, s.event_id, s.match_id, s.tournament_name, s.event_name, {other},"
                " {won}, {mine}, {theirs} FROM v_sets_1v1 s WHERE s.{me} = " + str(player) + within)
        sets = query.rows(f"{side.format(other='s.loser_id', won=1, mine='s.winner_games', theirs='s.loser_games', me='winner_id')}"
                          f" UNION ALL {side.format(other='s.winner_id', won=0, mine='s.loser_games', theirs='s.winner_games', me='loser_id')}"
                          " ORDER BY start_date, start_time, event_id, match_id")
        rows = [[set_event(r[4], r[5]), r[0], names.get(r[6], r[6]), r[6], "won" if r[7] else "lost", r[8], r[9]]
                for r in sets]
    else:
        within = "".join(f" AND {c}" for c in narrow.where("m"))
        mine = query.rows("SELECT m.match_id, m.event_id, m.start_date, m.side, m.won, m.games_won, m.games_lost FROM"
                          f" v_match_results m WHERE m.player_id = {player} AND m.mode = '2v2'{within}"
                          " ORDER BY m.start_date, m.match_id")
        ids = ", ".join(quoted(r[0]) for r in mine) or "NULL"
        sides = {}
        for match_id, side_no, pid in query.rows(f"SELECT match_id, side, player_id FROM v_match_results WHERE match_id"
                                                 f" IN ({ids})"):
            sides.setdefault(match_id, {}).setdefault(side_no, []).append(pid)
        rows = []
        for match_id, event_id, date, side_no, won, gw, gl in mine:
            partners = [names.get(p, p) for p in sides.get(match_id, {}).get(side_no, []) if p != player]
            others = [p for s_no, ps in sides.get(match_id, {}).items() if s_no != side_no for p in ps]
            rows.append([tools.events.events.get(event_id, {}).get("name", event_id), date,
                         " / ".join(str(names.get(p, p)) for p in others), others, "won" if won else "lost", gw, gl,
                         " / ".join(map(str, partners))])
    return rows


def player_sets(query, tools, player_id, result=None, mode="1v1", year=None, since=None, until=None, event=None,
                region=None):
    """One player's sets, from their side: each with its event, date, opponents, result and score, oldest first, and
    how many they won and lost. Live, "who did zivai lose to at bcx 2023" had no tool: head_to_head was called
    without an opponent (the 2026-11-21 audit, a39)."""
    player, name, given = person(tools, player_id)
    mode = one_mode(mode)
    word = str(result or "").strip().casefold()
    keep = {"": None, "all": None, "won": 1, "wins": 1, "win": 1, "lost": 0, "losses": 0, "loss": 0}.get(word, "?")
    if keep == "?":
        raise Refused(f"result is 'won' or 'lost', or left out for every set, not {result!r}")
    narrow = narrowing(tools, year, since, until, event, region)
    if narrow.found and not narrow.found.usable:
        return unanswered("player_sets", narrow.found, query)
    rows = sets_of(query, tools, player, mode, narrow)
    wins = sum(r[4] == "won" for r in rows)
    shown = [r for r in rows if keep is None or (r[4] == "won") == bool(keep)]
    notes = ((narrow.found.notes + status_notes(query, narrow.found.events)) if narrow.found else []) + narrow.notes
    if given != player:
        notes.append(merged(given, player, name))
    notes.append(f"Each set is from {name}'s side: player_games are {name}'s, opponent_games the other side's."
                 + ("" if rows else f" {name} has no counted {mode} sets here."))
    columns = ["event", "date", "opponent", "opponent_id", "result", "player_games", "opponent_games"] + (
        ["partner"] if mode == "2v2" else [])
    what = {None: "sets", 1: "sets won", 0: "sets lost"}[keep]
    return observation("player_sets", ", ".join([SETS_SCOPE if mode == "1v1" else f"{SCOPE}, 2v2 sets", *narrow.said]),
                       notes, [table(f"{name}'s {mode} sets here", ["player", "sets", "won", "lost"],
                                     [[name, len(rows), wins, len(rows) - wins]]),
                               table(f"{name}'s {what}, oldest first", columns, shown, optional=True) if shown else None],
                       query.ran, player={"player_id": player, "name": name}, event=narrow.found and narrow.found.about)


# notable_wins

def notable_wins(query, tools, player_id, top=5, mode=None, year=None, since=None, until=None, event=None, region=None):
    """The best players a player has beaten, 1v1 and 2v2 apart, by the opponent's own record. Live, a player's notable
    wins were 1v1 alone, or the opponents beaten most often, and a join gave 214 wins over someone beaten twice
    (2026-12-30)."""
    player, name, given = person(tools, player_id)
    top = whole(top, "top")
    mode = None if mode is None else one_mode(mode)
    narrow = narrowing(tools, year, since, until, event, region)
    if narrow.found and not narrow.found.usable:
        return unanswered("notable_wins", narrow.found, query)
    modes, names = [mode] if mode else ["1v1", "2v2"], tools.resolver.names
    sets = {m: sets_of(query, tools, player, m, narrow) for m in modes}
    against = {m: {} for m in modes}  # {opponent: their sets against the player, oldest first}
    for m in modes:
        for row in sets[m]:
            for opponent in row[3] if isinstance(row[3], list) else [row[3]]:
                against[m].setdefault(opponent, []).append(row)
    beat = {m: {o for o, rows in against[m].items() if any(r[4] == "won" for r in rows)} for m in modes}
    ids = ", ".join(map(str, sorted(set().union(*beat.values())))) or "NULL"
    record = {pid: rest for pid, *rest in query.rows(
        "SELECT r.player_id, SUM(r.placement = 1), SUM(r.placement <= 3), SUM(r.placement <= 8), MIN(r.placement)"
        f" FROM v_results r WHERE r.player_id IN ({ids}) GROUP BY r.player_id")}
    notes = ((narrow.found.notes + status_notes(query, narrow.found.events)) if narrow.found else []) + narrow.notes
    if given != player:
        notes.append(merged(given, player, name))
    notes.append("Notable means the opponent's own record: ranked by their official wins, then medals, then top 8s, all"
                 " time, 1v1 and 2v2 together. Say so. sets_won and sets_lost are this player's against them in the"
                 " table's mode, and the event, date and score are the latest set won.")
    out = []
    for m in modes:
        rows = []
        for o in beat[m]:
            won = [r for r in against[m][o] if r[4] == "won"]
            last = won[-1]
            rows.append([names.get(o), o, *record.get(o, [0, 0, 0, None]), len(won), len(against[m][o]) - len(won),
                         last[0], last[1], None if last[5] is None else f"{last[5]}-{last[6]}",
                         *([last[2], last[7]] if m == "2v2" else [])])
        rows.sort(key=lambda r: (-r[2], -r[3], -r[4], r[5] or 10**6, str(r[0] or r[1]).casefold()))
        if not rows:
            notes.append(f"{name} has no {m} set won here.")
            continue
        listed = rows[:top]
        if not any(r[4] for r in listed):
            notes.append(f"No opponent {name} beat in {m} here has an official top 8: say so. best is their best placement.")
        notes.append(f"{name} has beaten {len(rows)} different opponent{'' if len(rows) == 1 else 's'} in {m} here.")
        out.append(table(f"the best players {name} has beaten in {m}" + (
            ": in the latest set won, the team beaten and the partner" if m == "2v2" else ""),
            ["opponent", "opponent_id", "opponents_wins", "opponents_medals", "opponents_top8s", "opponents_best", "sets_won",
             "sets_lost", "latest_event", "date", "score", *(["team_beaten", "partner"] if m == "2v2" else [])], listed))
    return observation("notable_wins", ", ".join([SCOPE, *(["sets in " + mode] if mode else ["1v1 and 2v2 sets"]),
                                                  *narrow.said]), notes, out, query.ran,
                       player={"player_id": player, "name": name}, event=narrow.found and narrow.found.about)


# win_chain

CHAIN_ROWS = 24  # links of win_chain's chains listed: more chains of the same length are counted instead
CHAINS_READ = 2000  # chains compared to choose the ones listed


def beaten(query, players, within, back=False):
    """{player: the players they beat in a 1v1 set}, or with back the players who beat them, for a set of players."""
    me, them = ("loser_id", "winner_id") if back else ("winner_id", "loser_id")
    out = {}
    for one, other in query.rows(f"SELECT DISTINCT s.{me}, s.{them} FROM v_sets_1v1 s WHERE s.{me} IN"
                                 f" ({', '.join(map(str, sorted(players)))}){within}"):
        if one != other:
            out.setdefault(one, set()).add(other)
    return out


def shortest_chains(query, start, goal, within):
    """Every shortest chain of 1v1 wins from start to goal, as lists of players each of whom beat the next, at most
    CHAINS_READ of them; [] when no chain joins them. The search goes out from both ends, the smaller one first, and reads only the players it
    reaches: all 208,000 sets take 12 s."""
    ahead, behind = [{start}], [{goal}]  # the players each step reaches from start, and from goal
    after, seen = {}, ({start}, {goal})  # after: {player: the players they beat on the way}
    while not ahead[-1] & behind[-1]:
        back = len(behind[-1]) < len(ahead[-1])
        levels, known = (behind, seen[1]) if back else (ahead, seen[0])
        reached = set()
        for one, others in beaten(query, levels[-1], within, back).items():
            new = others - known
            reached |= new
            for other in new:
                winner, loser = (other, one) if back else (one, other)
                after.setdefault(winner, set()).add(loser)
        if not reached:
            return []
        known |= reached
        levels.append(reached)
    layers = [*ahead[:-1], ahead[-1] & behind[-1], *behind[-2::-1]]
    reaches = [layers[-1]]  # the players of each layer who lead to goal, so no dead end is followed
    for layer in layers[-2::-1]:
        reaches.insert(0, {p for p in layer if after.get(p, set()) & reaches[0]})
    chains = [[start]]
    for layer in reaches[1:]:
        chains = [[*chain, p] for chain in chains for p in sorted(after.get(chain[-1], set()) & layer)][:CHAINS_READ]
    return chains


def win_chain(query, tools, player_id, target_id, year=None, since=None, until=None, event=None, region=None):
    """The fewest 1v1 wins that lead from one player to another, each player having beaten the next. Live, "how many
    match win degrees is blueguys away from sandstorm" ran into 30 s queries and ended with invented names, and
    another answer counted a loss as a link (2026-12-30)."""
    player, name, given = person(tools, player_id)
    target, other, given_target = person(tools, target_id, "target_id")
    if player == target:
        raise Refused(f"player_id and target_id are both {name}: pass the two players' player_ids")
    narrow = narrowing(tools, year, since, until, event, region)
    if narrow.found and not narrow.found.usable:
        return unanswered("win_chain", narrow.found, query)
    within = "".join(f" AND {c}" for c in narrow.where("s"))
    chains, names = shortest_chains(query, player, target, within), tools.resolver.names
    notes = ((narrow.found.notes + status_notes(query, narrow.found.events)) if narrow.found else []) + narrow.notes
    notes += [n for n in (merged(given, player, name), merged(given_target, target, other)) if n]
    about = {"player": {"player_id": player, "name": name}, "target": {"player_id": target, "name": other},
             "event": narrow.found and narrow.found.about}
    scope = ", ".join([SETS_SCOPE, *narrow.said])
    if not chains:
        notes.append(f"No chain of 1v1 wins leads from {name} to {other} here: say so.")
        return observation("win_chain", scope, notes, [], query.ran, **about)
    wins = len(chains[0]) - 1
    links = sorted({link for chain in chains for link in zip(chain, chain[1:])})
    sets = {}
    for i in range(0, len(links), 200):
        pairs = " OR ".join(f"(s.winner_id = {a} AND s.loser_id = {b})" for a, b in links[i:i + 200])
        for a, b, *r in query.rows("SELECT s.winner_id, s.loser_id, s.tournament_name, s.event_name, s.start_date,"
                                   f" s.winner_games, s.loser_games FROM v_sets_1v1 s WHERE ({pairs}){within}"
                                   " ORDER BY s.start_date, s.start_time, s.match_id"):
            sets.setdefault((a, b), []).append(r)
    chains.sort(key=lambda c: (-min(len(sets[link]) for link in zip(c, c[1:])),
                               [str(names.get(p) or p).casefold() for p in c]))
    listed = chains[:max(1, CHAIN_ROWS // wins)]
    rows = []
    for i, chain in enumerate(listed, 1):
        for step, link in enumerate(zip(chain, chain[1:]), 1):
            tournament, its_event, date, won, lost = sets[link][-1]
            rows.append([i, step, names.get(link[0]), link[0], names.get(link[1]), link[1], len(sets[link]),
                         set_event(tournament, its_event), date, None if won is None else f"{won}-{lost}"])
    notes.append(f"{name} is {wins} win{'' if wins == 1 else 's'} away from {other}: the shortest chain, each player in it"
                 " having beaten the next in a 1v1 set. A loss is never a link."
                 + (f" So {name} is {wins - 1} win{'' if wins == 2 else 's'} away from someone who has beaten {other}."
                    if wins > 1 else f" {name} has beaten {other} directly."))
    count = f"{len(chains)}{' or more' if len(chains) == CHAINS_READ else ''}"
    if len(chains) > 1:
        notes.append(f"{count} different chains are this short" + (f": {len(listed)} are listed, those whose links were"
                     " won the most often first" if len(listed) < len(chains) else "") + ". One is enough for an answer,"
                     " unless the question asks for all.")
    notes.append("Each row is one win of its chain, with the latest set the winner won against that player: its event, date"
                 " and score. sets_won is how many they have won against them. Give a win its own row's event and score.")
    return observation("win_chain", scope, notes, [
        table(f"the shortest chains of wins from {name} to {other}, a win per row",
              ["chain", "step", "winner", "winner_id", "beat", "beat_id", "sets_won", "latest_event", "date", "score"],
              rows)], query.ran, **about)


# win_streaks

def streaks_of(results):
    """A player's runs of consecutive wins in one mode, from their results there in time order, each (placement,
    tournament, event, date, format): [(the wins, the result that ended the run, None if none did)]."""
    out, wins = [], []
    for r in results:
        if r[0] == 1:
            wins.append(r)
        elif wins:
            out.append((wins, r))
            wins = []
    return out + ([(wins, None)] if wins else [])


def win_streaks(query, tools, top=5, mode=None, player_id=None, year=None, since=None, until=None, region=None, event=None):
    """The most official events won in a row: consecutive 1st places among the results a player has in one mode, any other
    placement ending the run. 1v1 and 2v2 are counted apart, so a run in one isn't ended by the other. With player_id,
    that player's runs. Live, "who has the longest tournament winstreak" got the most wins in all, and "i mean
    consecutive tournaments won" ran out of steps (2026-12-25)."""
    top, mode = whole(top, "top"), None if mode is None else one_mode(mode)
    narrow = narrowing(tools, year, since, until, event, region)
    if narrow.found and not narrow.found.usable:
        return unanswered("win_streaks", narrow.found, query)
    player, name, given = person(tools, player_id) if player_id is not None else (None, None, None)
    where, scope = conditions(mode, narrow)
    who = f"r.player_id = {player}" if player else "r.player_id IN (SELECT player_id FROM v_official_wins)"
    results = {}
    for pid, m, *r in query.rows(
            "SELECT r.player_id, r.mode, r.placement, r.tournament_name, r.event_name, r.start_date, r.format"
            f" FROM v_results r WHERE {' AND '.join([who, *where])} ORDER BY r.start_date, r.start_time, r.event_id"):
        results.setdefault((pid, m), []).append(r)
    runs = [(len(wins), pid, m, wins, end) for (pid, m), rs in results.items() for wins, end in streaks_of(rs)]
    names = tools.resolver.names
    runs.sort(key=lambda r: (-r[0], r[3][0][3], (names.get(r[1]) or "").casefold()))
    lengths = [r[0] for r in runs]
    ranked = [(1 + lengths.index(r[0]), *r) for r in runs]
    kept = [g for g in tie_groups([r for r in ranked if r[0] <= top])]
    listed, left = [], []
    for group in kept:  # a tie is listed whole or counted, never split
        (left if left or listed and len(listed) + len(group) > RANKED_AT_MOST else listed).extend(group)
    notes = ((narrow.found.notes + status_notes(query, narrow.found.events)) if narrow.found else []) + narrow.notes
    if given != player:
        notes.append(merged(given, player, name))
    notes.append("A win streak is official events won in a row: consecutive 1st places among all the results a player has in"
                 " that mode, 1v1 and 2v2 counted apart. Only another placement ends it: an event the player didn't enter doesn't."
                 " Say it was counted so."
                 + (f" Only the results {' '.join(narrow.said)} count here: others neither end a streak nor add to it."
                    if narrow else ""))
    if any(w[4] == "crew_battle" for r in listed for w in r[4]):
        notes.append("Crew battles count as 1v1: a streak with crew_battles above 0 includes that many team wins. Say so.")
    if mode != "1v1" and any(r[3] == "2v2" for r in listed) and not player:
        notes.append("Partners who won the same 2v2 events in a row have a row each: name them as a pair.")
    if len({r[0] for r in listed}) < len(listed):
        notes.append("Streaks on the same rank are tied: give them the same place.")
    if left:
        notes.append(f"Past {RANKED_AT_MOST} rows a tie isn't split, so {len(left)} more streaks, of {left[0][1]} or fewer"
                     " wins, are counted but not listed: say so.")
    if not listed:
        notes.append(f"{name or 'No player'} has {'no' if player else 'an'} official win here ({scope}).")
    rows = [[rank, names.get(pid), pid, m, n, set_event(wins[0][1], wins[0][2]), wins[0][3], set_event(wins[-1][1], wins[-1][2]),
             wins[-1][3], f"{ordinal(end[0])} at {set_event(end[1], end[2])}, {end[3]}" if end else "not ended: no later"
             " result here", sum(w[4] == "crew_battle" for w in wins)] for rank, n, pid, m, wins, end in listed]
    tables = [table(f"{f'{name}' + chr(39) + 's' if player else 'the longest'} win streaks, everyone ranked {ordinal(top)}"
                    " or better", ["rank", "player", "player_id", "mode", "wins_in_a_row", "first_win", "from", "last_win",
                                   "to", "ended_by", "crew_battles"], rows) if rows else None]
    if player and listed and listed[0][1] > 1:
        tables.append(table(f"the events of {name}'s longest streak", ["event", "date"],
                            [[set_event(w[1], w[2]), w[3]] for w in listed[0][4]], optional=True))
    return observation("win_streaks", scope, notes, tables, query.ran,
                       player=player and {"player_id": player, "name": name}, event=narrow.found and narrow.found.about)


# longest_spans

def longest_spans(query, tools, by="medals", top=5, mode=None, player_id=None, min_results=None, year=None, since=None,
                  until=None, region=None, event=None):
    """How long players have been placing at the top: the time from each one's first win, medal or top 8 to their latest.
    Live, "getting top 3 for the longest amount of time" had only hand-written SQL, whose follow-ups for NA, SA and EU
    guessed at regions (2026-12-26). A span can rest on two results years apart, so each row has its results and the
    longest time between two of them."""
    by, top = one_by(by), whole(top, "top")
    mode = None if mode is None else one_mode(mode)
    least = 2 if min_results is None else max(2, whole(min_results, "min_results"))
    narrow = narrowing(tools, year, since, until, event, region)
    if narrow.found and not narrow.found.usable:
        return unanswered("longest_spans", narrow.found, query)
    player, name, given = person(tools, player_id) if player_id is not None else (None, None, None)
    where, scope = conditions(mode, narrow)
    where = [f"r.player_id = {player}"] * bool(player) + [f"r.placement <= {BY[by]}", "r.start_date IS NOT NULL"] + where
    rows = query.rows(
        "WITH kept AS (SELECT r.player_id, r.start_date, julianday(r.start_date) - LAG(julianday(r.start_date)) OVER"
        f" (PARTITION BY r.player_id ORDER BY r.start_date) AS gap FROM v_results r WHERE {' AND '.join(where)}),"
        " spans AS (SELECT player_id, MIN(start_date) AS first, MAX(start_date) AS latest, julianday(MAX(start_date))"
        " - julianday(MIN(start_date)) AS days, COUNT(*) AS results, MAX(gap) AS gap FROM kept GROUP BY player_id"
        f" HAVING results >= {least} AND days > 0), ranked AS (SELECT *, RANK() OVER (ORDER BY days DESC) AS rank FROM spans)"
        " SELECT ranked.rank, p.name, ranked.player_id, ROUND(days / 365.25, 1), first, latest, results,"
        f" ROUND(gap / 365.25, 1) FROM ranked JOIN players p ON p.player_id = ranked.player_id WHERE ranked.rank <= {top}"
        " ORDER BY ranked.rank, p.name")
    listed, left = [], []
    for members in tie_groups(rows):  # a tie is listed whole or counted, never split
        (left if left or listed and len(listed) + len(members) > RANKED_AT_MOST else listed).extend(members)
    what = CUTS[BY[by]]
    notes = ((narrow.found.notes + status_notes(query, narrow.found.events)) if narrow.found else []) + narrow.notes
    if given != player:
        notes.append(merged(given, player, name))
    notes.append(f"A span is the time from a player's first to their latest of these results: {what}. Say it was counted so."
                 " It isn't time spent at the top without a break: longest_gap_years is the longest they went without one."
                 f" Give each player's number of {by} beside the span, and say when a span rests on few of them."
                 + (f" Only players with {least} or more are ranked." if min_results is not None else ""))
    if len({r[0] for r in listed}) < len(listed):
        notes.append("Players on the same rank are tied: give them the same place.")
    if left:
        notes.append(f"Past {RANKED_AT_MOST} rows a tie isn't split, so {len(left)} more players are counted but not"
                     " listed: say so.")
    if not listed:
        notes.append(f"{name or 'No player'} {'has fewer than' if player else 'has'} {least} {what} on different days here ({scope}).")
    return observation("longest_spans", scope, notes, [
        table(f"{name}'s span" if player else f"players ranked by the time from their first to their latest of these: {what},"
              f" everyone ranked {ordinal(top)} or better",
              ["rank", "player", "player_id", "span_years", "first", "latest", by, "longest_gap_years"],
              [[None, *r[1:]] if player else r for r in listed])] if listed else [], query.ran,
        player=player and {"player_id": player, "name": name}, event=narrow.found and narrow.found.about)


# rank_records

LAST = {"last", "last place", "dead last", "finished last"}


def one_record(value):
    """A record argument as (wins, losses), as a model may write it: '0-2', '0 2', '0 wins 2 losses'; or None for last
    place, which is 0-2 without a free win."""
    text = " ".join(str(value).split()).casefold()
    if text in LAST:
        return None
    found = re.fullmatch(r"(\d{1,2})\s*(?:w|wins?)?\s*(?:-|–|:|,|and|\s)\s*(\d{1,2})\s*(?:l|loss(?:es)?|loses?)?", text)
    if not found:
        raise Refused(f"record is a tournament's sets won and lost, such as '0-2' or '1-2', or 'last', not {value!r}")
    return int(found[1]), int(found[2])


def rank_records(query, tools, record=None, top=5, mode=None, player_id=None, year=None, since=None, until=None,
                 region=None, event=None):
    """The players who finished the most tournaments with one set record (v_set_records), such as 0-2; with player_id,
    that player's tournaments with it. Live, "players with the most 0-2" was answered with sets lost 2-0, and "finished a
    tournament with 0 wins 2 loses" with placements of 33rd or lower (2026-12-26). It counts played sets: an opponent's DQ
    is no win. Only last place asks that no DQ let them through either (2026-12-27)."""
    asked = one_record(record)
    won, lost = asked or (0, 2)
    record, did = (f"{won}-{lost}", f"went {won}-{lost}") if asked else ("last", "finished last")
    top, mode = whole(top, "top"), None if mode is None else one_mode(mode)
    narrow = narrowing(tools, year, since, until, event, region)
    found = narrow.found
    if found and not found.usable:
        return unanswered("rank_records", found, query)
    player, name, given = person(tools, player_id) if player_id is not None else (None, None, None)
    where, scope = conditions(mode, narrow)
    where = [f"r.player_id = {player}"] * bool(player) + where
    hit = f"r.sets_won = {won} AND r.losses = {lost}" + ("" if asked else " AND r.free_wins = 0")
    kept = f" WHERE {' AND '.join(where)}" if where else ""
    counts = {did: f"SUM({hit})", "tournaments": "COUNT(*)"}
    if not mode:
        counts |= {f"{record} in 1v1": f"SUM({hit} AND r.mode = '1v1')", f"{record} in 2v2": f"SUM({hit} AND r.mode = '2v2')"}
    rows = query.rows(
        f"WITH counted AS (SELECT r.player_id, {', '.join(f'{sql} AS c{i}' for i, sql in enumerate(counts.values()))}"
        f" FROM v_set_records r{kept} GROUP BY r.player_id HAVING c0 > 0),"
        " ranked AS (SELECT *, RANK() OVER (ORDER BY c0 DESC) AS rank FROM counted)"
        f" SELECT ranked.rank, p.name, ranked.player_id, {', '.join(f'c{i}' for i in range(len(counts)))} FROM ranked"
        f" JOIN players p ON p.player_id = ranked.player_id WHERE ranked.rank <= {top} ORDER BY ranked.rank, p.name")
    listed, left = [], []
    for members in tie_groups(rows):  # a tie is listed whole or counted, never split
        (left.append if left or len(listed) + len(members) > RANKED_AT_MOST else listed.extend)(members)
    notes = (found.notes + status_notes(query, found.events) if found else []) + narrow.notes
    if given != player:
        notes.append(merged(given, player, name))
    if asked:
        notes.append(f"{record} is the sets a player played, won and lost, at one tournament. A DQ or a forfeit isn't a played"
                     " set, so neither side's record has it. Crew battles are left out."
                     + (" Some of these players got through a round by an opponent's DQ, so 0-2 isn't always last place: for"
                        " that, record='last'." if asked == (0, 2) else ""))
    else:
        notes.append("Finishing last is counted as going 0-2 (two sets lost, none won) without getting through a round by an"
                     " opponent's DQ either. Say so: no-shows can place lower. Crew battles are left out.")
    if left:
        notes.append(f"Past {RANKED_AT_MOST} rows a tie isn't split, so these players are counted but not listed: "
                     + joined([f"{len(g)} tied at rank {g[0][0]} who {did} {g[0][3]} time{'s' * (g[0][3] != 1)} each"
                               for g in left[:3]]) + ". Say how many there are.")
    if len({row[0] for row in listed}) < len(listed):
        notes.append("Players on the same rank are tied: give them the same place.")
    if not mode and listed:
        notes.append("A tournament's 1v1 and 2v2 are separate events, and each counts. Say so.")
    if not rows:
        notes.append(f"{name or 'No player'} {'never ' * bool(player)}{did} here ({scope}).")
    tables = [table(f"{name}'s count" if player else f"players ranked by the tournaments they {did} at, everyone"
                    f" ranked {ordinal(top)} or better", ["rank", "player", "player_id", *counts],
                    [[None, *r[1:]] if player else r for r in listed]) if listed else None]
    if player and listed:
        at = query.rows(f"SELECT r.tournament_name, r.event_name, r.start_date, r.mode FROM v_set_records r{kept} AND {hit}"
                        " ORDER BY r.start_date DESC, r.start_time DESC")
        tables.append(table(f"the tournaments {name} {did} at, newest first", ["event", "date", "mode"],
                            [[event_name(t, e), d, m] for t, e, d, m in at], optional=True))
    return observation("rank_records", scope, notes, tables, query.ran,
                       player=player and {"player_id": player, "name": name}, event=found and found.about)


# dominant_wins

@dataclass(frozen=True)
class Run:
    """One official win with the winner's run: their counted sets in that competition, every phase included, as
    v_win_runs counts them (games over scored sets only, None when none was scored)."""
    player_id: int
    tournament_name: str
    event_name: str
    start_date: str
    mode: str
    sets_played: int
    sets_dropped: int
    games_won: int | None
    games_lost: int | None
    unscored_sets: int
    competition_key: str | None = None  # one per win: a 2v2 win's partners share it


def win_runs(query, where):
    """The wins `where` keeps, with their runs, as v_win_runs has them, in two queries: the wins, then every set of
    their winners in one statement, summed per win here. v_win_runs' six subqueries per win took over 30 s with the
    agent's Python for every win (a35 in round six's reruns); this takes about 8 s, with the same rows on eval-v1."""
    wins = query.rows("SELECT w.player_id, w.competition_key, w.tournament_name, w.event_name, w.start_date, w.mode"
                      " FROM v_official_wins w WHERE " + " AND ".join(where))
    if not wins:
        return []
    sums = {}
    for player, key, won, games_won, games_lost, scored in query.rows(
            "SELECT m.player_id, m.competition_key, m.won, m.games_won, m.games_lost, m.is_scored FROM v_match_results m"
            f" WHERE m.player_id IN ({', '.join(sorted({str(w[0]) for w in wins}))})"):
        total = sums.setdefault((player, key), [0, 0, 0, 0, 0, 0])  # sets, dropped, games won, lost, unscored, scored
        total[0] += 1
        total[1] += 1 - won
        total[4] += 1 - scored
        if scored:
            total[2], total[3], total[5] = total[2] + games_won, total[3] + games_lost, total[5] + 1
    runs = []
    for player, key, tournament, event, date, mode in wins:
        n, dropped, won, lost, unscored, scored = sums.get((player, key), [0, 0, 0, 0, 0, 0])
        runs.append(Run(player, tournament, event, date, mode, n, dropped, won if scored else None,
                        lost if scored else None, unscored, key))
    return runs


WIN_ORDERS = {"dominance": "dominance", "dominant": "dominance", "sets": "sets", "longest": "sets", "length": "sets",
              "sets_played": "sets", "most_sets": "sets"}  # dominant_wins' by, as a model may write it


def ranked_runs(runs, names, by="dominance"):
    """[(rank, run, player_ids)], each win once with its winners together: a 2v2 win's partners have the same run, one
    per partner in v_win_runs, so a team is one row and counts once. by="dominance": the decided rule, a run with any
    unscored set after every fully scored one, a win without counted sets last; then the fewest games lost, the fewest
    sets dropped, the most games won. by="sets": the most sets played, the longest runs. Ties share a rank, as RANK()
    gives it, in date order, then by name."""
    wins = {}
    for r in runs:
        wins.setdefault(r.competition_key or (r.tournament_name, r.event_name, r.start_date, r.mode), (r, []))[1].append(
            r.player_id)

    def key(r):
        if by == "sets":
            return (-r.sets_played,)
        return (r.sets_played == 0, r.unscored_sets > 0, r.games_lost or 0, r.sets_dropped, -(r.games_won or 0))

    def name(p):
        return (names.get(p) or "").casefold()
    ordered = sorted(((r, sorted(ids, key=name)) for r, ids in wins.values()),
                     key=lambda e: (key(e[0]), e[0].start_date, name(e[1][0])))
    out, rank = [], 0
    for i, (r, ids) in enumerate(ordered):
        if not i or key(r) != key(ordered[i - 1][0]):
            rank = i + 1
        out.append((rank, r, ids))
    return out


def dominant_wins(query, tools, top=5, mode=None, player_id=None, flawless=False, year=None, since=None, until=None,
                  event=None, region=None, by="dominance"):
    """Official wins ranked by the decided dominance rule (v_win_runs): the fewest games lost across the run, then the
    fewest sets dropped, then the most games won; a run with any unscored set after every fully scored one; crew
    battles left out. by="sets" ranks them by the most sets played instead, the longest runs to a win, every phase and
    both brackets counted. flawless keeps the runs without a dropped game. Live, "who won an event without dropping a
    game" was looked up as an event's name (the 2026-11-21 audit, a35), and "tell me the top 5 longest tournament runs
    to the win" was answered with losers_runs, which counts the losers' bracket sets alone (2026-12-21)."""
    top = whole(top, "top")
    order = WIN_ORDERS.get(re.sub(r"[^a-z]+", "_", str(by).strip().casefold()).strip("_"))
    if order is None:
        raise Refused(f"by is 'dominance' or 'sets' (the longest runs, the most sets played), not {by!r}")
    mode = None if mode is None else one_mode(mode)
    flawless = flawless is True or str(flawless).strip().casefold() in ("true", "yes", "1")
    narrow = narrowing(tools, year, since, until, event, region)
    if narrow.found and not narrow.found.usable:
        return unanswered("dominant_wins", narrow.found, query)
    player, name, given = person(tools, player_id) if player_id is not None else (None, None, None)
    where = ["w.format <> 'crew_battle'"] + ([f"w.mode = '{mode}'"] if mode else []) + narrow.where("w") + (
        [f"w.player_id = {player}"] if player else [])
    runs = win_runs(query, where)
    if flawless:
        runs = [r for r in runs if r.games_lost == 0 and not r.unscored_sets]
    names = dict(query.rows("SELECT player_id, name FROM players WHERE player_id IN"
                            f" ({', '.join(sorted({str(r.player_id) for r in runs})) or 'NULL'})"))

    def credited(ids):
        return " / ".join(str(names.get(p)) for p in ids)
    ranked = ranked_runs(runs, names, order)
    rows = ranked if flawless else [(rank, run, ids) for rank, run, ids in ranked if rank <= top]
    listed = [[rank, credited(ids), ids if len(ids) > 1 else ids[0],
               set_event(r.tournament_name, r.event_name), r.start_date, r.mode, r.sets_played, r.sets_dropped,
               r.games_won, r.games_lost, r.unscored_sets] for rank, r, ids in rows]
    notes = ((narrow.found.notes + status_notes(query, narrow.found.events)) if narrow.found else []) + narrow.notes
    if given != player:
        notes.append(merged(given, player, name))
    flawless_note = f" flawless keeps the {len(listed)} wins without a dropped game." if flawless else ""
    if order == "sets":
        notes.append("The longest runs to a win: the most sets the winner played at the event, every phase and both"
                     " brackets counted; DQs and forfeits aren't sets, and crew battles are left out. A 2v2 team is one"
                     " row." + flawless_note)
    else:
        notes.append("Dominance is the decided rule: the fewest games lost across the run, then the fewest sets"
                     " dropped, then the most games won; a run with any set of no recorded score ranks after every fully"
                     " scored one, and crew battles are left out." + flawless_note)
    if len({row[0] for row in listed}) < len(listed):
        notes.append("Wins on the same rank are tied: give them the same place.")
    # a run with unscored sets that would rank near the top on its scored games alone, in one line
    if not flawless and order == "dominance":
        bar = max((r.games_lost for _, r, _ in rows if not r.unscored_sets and r.games_lost is not None), default=0)
        buried = [(r, ids) for _, r, ids in ranked
                  if r.unscored_sets and r.games_lost is not None and r.games_lost <= bar][:3]
        if buried:
            notes.append("Ranked after them, as their runs have sets with no recorded score, though their scored games"
                         " would rank near the top: " + "; ".join(
                             f"{credited(ids)}, {set_event(r.tournament_name, r.event_name)}" for r, ids in buried)
                         + ". Say so in one line.")
    if not listed:
        notes.append("No official win here fits." if flawless or player or narrow else "No official wins here.")
    title = (f"{name}'s wins" if player else "official wins") + (
        ", without a dropped game" if flawless else ", the longest runs first" if order == "sets" else
        ", the most dominant first")
    columns = ["rank", "player", "player_id", "event", "date", "mode", "sets_played", "sets_dropped", "games_won",
               "games_lost", "unscored_sets"]
    return observation("dominant_wins", ", ".join([SCOPE, mode or "1v1 and 2v2", *narrow.said]), notes,
                       [table(title, columns, listed, optional=flawless) if listed else None], query.ran,
                       player=player and {"player_id": player, "name": name}, event=narrow.found and narrow.found.about)


# losers_runs

# How a run through the losers' bracket ended, by the value of its argument, as the table says it
ENDINGS = {"won": "won the event", "lost_reset": "lost the grand final reset", "lost_final": "lost the grand final",
           "lost_in_losers": "lost in the losers' bracket", "disqualified": "went out by a DQ or a forfeit",
           "went_on": "went on to a later phase", "unknown": "ended in a way the data doesn't show"}
ENDING_WORDS = {"reset": "lost_reset", "lost_the_reset": "lost_reset", "lost_grand_final_reset": "lost_reset",
                "grand_final": "lost_final", "lost_grand_final": "lost_final", "lost_the_grand_final": "lost_final",
                "eliminated": "lost_in_losers", "lost": "lost_in_losers", "won_the_event": "won", "win": "won",
                "champion": "won", "dq": "disqualified", "dqed": "disqualified", "dq_d": "disqualified",
                "disqualification": "disqualified", "forfeit": "disqualified", "forfeited": "disqualified"}
SIDE_ORDER = {"winners": 0, "losers": 1, "grand": 2}  # a side's sets in one bracket, in the order it plays them


def ending(value):
    """An ended argument as one of ENDINGS' keys, as a model may write it."""
    word = re.sub(r"[^a-z]+", "_", str(value).strip().casefold()).strip("_")
    word = ENDING_WORDS.get(word, word)
    if word not in ENDINGS:
        raise Refused(f"ended is one of {', '.join(ENDINGS)}, not {value!r}")
    return word


RUNS_SECONDS = 300  # reading every bracket set, once per snapshot (all_runs): about 30 s with the agent's Python
RUNS, RUNS_LOCK = {}, threading.Lock()


@dataclass(frozen=True, slots=True)
class LosersRun:
    """A side's losers' bracket sets won in a row at one event, and how the run ended (ENDINGS), read from the set that
    ended it: against whom, and the grand final's scores from the run's side, its reset second. Sides are player_ids,
    sorted."""
    team: tuple
    event_id: str
    date: str
    mode: str
    wins: int
    first_round: str
    last_round: str
    brackets: int  # the brackets it ran through: a pool's losers' bracket can lead into the next phase's
    how: str
    against: tuple | None
    final: str | None


def all_runs(path, ran=None):
    """Every run through the losers' bracket at the snapshot's official events, crew battles left out, worked out once
    per snapshot and kept, as a build never changes: about 430,000 sets, 30 s with the agent's Python. ran gets the SQL
    when this call reads them. The live server starts it in the background (app/server/main.py), so no visitor waits
    for it."""
    with RUNS_LOCK:
        if path not in RUNS:
            RUNS[path] = runs_of(path, ran if ran is not None else [])
        return RUNS[path]


def runs_of(path, ran):
    """The runs of all_runs, read from the tables by v_match_results' rules, one event at a time: holding every set at once
    took 560 MB. DQs and forfeits on the losers' side and in the grand final come too, with no winner: they're neither a
    win nor a loss, but can end a run. Reading the winners' side's as well took 20 s more and changed no run."""
    query = Query(path, RUNS_SECONDS)
    runs = []
    try:
        events = {e: (d, m) for e, d, m in query.rows(
            "SELECT v.event_id, v.start_date, v.counts_as FROM v_events v WHERE v.is_official = 1"
            " AND v.counts_as IS NOT NULL AND COALESCE(v.format, '') <> 'crew_battle'")}
        # each bracket's first start, from every set: 26 brackets have a start time on DQs alone, one of them the
        # bracket that decided CEO: Dreamland's 2v2 in 2017
        first = dict(query.rows("SELECT m.bracket_group, MIN(m.start_time) FROM matches m GROUP BY m.bracket_group"))
        merged = dict(query.rows("SELECT p.player_id, p.canonical_id FROM players p WHERE p.canonical_id <> p.player_id"))
        sql = ("SELECT m.event_id, m.match_id, m.bracket_group, m.bracket_side, m.round_number, m.round_name, m.start_time,"
               " m.winner_side, COALESCE(m.winner_side, m.reported_winner_side), m.side1_score, m.side2_score, m.is_scored,"
               " mp.side, mp.player_id FROM matches m JOIN match_players mp ON mp.match_id = m.match_id"
               " WHERE m.winner_side IS NOT NULL OR (m.is_no_contest = 1 AND m.bracket_side IN ('losers', 'grand'))"
               " ORDER BY m.event_id")
        query.ran.append(sql)
        current, sets, sides = None, {}, {}
        for row in query.db.execute(sql):
            if row[0] != current:
                if current in events:
                    runs += event_runs(current, *events[current], sets, sides, first)
                current, sets, sides = row[0], {}, {}
            if current in events:
                if row[1] not in sets:
                    sets[row[1]] = BracketSet._make(row[2:12])
                sides.setdefault((row[1], row[12]), set()).add(merged.get(row[13], row[13]))
        if current in events:
            runs += event_runs(current, *events[current], sets, sides, first)
        ran.extend(query.ran)
    finally:
        query.close()
    return runs


class BracketSet(NamedTuple):
    """A set as all_runs reads it, with its place in its bracket."""
    group: str
    bracket: str | None  # its side there: winners, losers or grand; None in a Swiss or round robin phase
    number: int | None
    name: str | None
    start: int | None
    winner: int | None  # None for a DQ or a forfeit
    through: int | None  # the winner, or the side a DQ or a forfeit let through: a 0-0 on Challengermode seldom says
    score1: int | None
    score2: int | None
    scored: int


def by_id(group):
    """A bracket's ID as a sort key that puts numbers in order."""
    return len(str(group)), str(group)


def last_bracket(sets, first):
    """The bracket whose grand final decided the event, as v_bracket_sets' in_last_bracket picks it: the one whose grand
    final came last, by its start time, or by its bracket's first when it has none. None without a grand final."""
    finals = [s for s in sets.values() if s.bracket == "grand"]
    return max(finals, key=lambda s: (s.start or first[s.group] or 0, by_id(s.group))).group if finals else None


def in_order(path, first, decider):
    """A side's sets at one event [(set, side, match_id)] in the order it played them: bracket by bracket, and in each
    the winners' side, the losers' and the grand final, by round.
    - The bracket with the event's grand final (decider) comes last. On the live build it started last at every event
      with several brackets that all have a start time (466 events).
    - The others go by the side's own first start there. A bracket's first start (first) isn't enough: when pools run in
      waves, the next phase starts before the last wave does, and 452 sides seemed to play on after a loss that put
      them out.
    - Where the side has no start time, a losers' set lost there makes the bracket its last. Otherwise it goes by the
      bracket's first start, or first of all when that's unknown too, as early pools are."""
    own, out = {}, set()
    for s, side, _ in path:
        if s.start:
            own[s.group] = min(own.get(s.group, s.start), s.start)
        if s.bracket == "losers" and s.through == 3 - side:
            out.add(s.group)

    def place(entry):
        s, _, match_id = entry
        when = own.get(s.group) or (math.inf if s.group in out else first[s.group] or 0)
        # by name after the round: a start.gg grand final and its reset are in one round, and may have no start time.
        # A forfeit goes before a set played in the same round: Challengermode can have both for one series
        return (s.group == decider, when, by_id(s.group), SIDE_ORDER.get(s.bracket, 0), s.number or 0, s.name or "",
                s.winner is not None, s.start or 0, match_id)
    return sorted(path, key=place)


def event_runs(event_id, date, mode, sets, sides, first):
    """One event's runs: each side's sets in the order it played them (in_order), and its losers' sets won in a row,
    each closed by the set after it. A DQ or a forfeit closes a run only in the grand final, or as the side's last set
    when it didn't go through: a run passes over any other, and over a Swiss or round robin phase. An early phase can
    have a grand final of its own, as the first day had at CEO: Dreamland 2017 and MAX MODE 2025. The side that lost it
    played on, so only the last bracket's (last_bracket) says how the event ended."""
    decider = last_bracket(sets, first)
    paths = {}
    for match_id, s in sets.items():
        for side in (1, 2):
            if (match_id, side) in sides:
                paths.setdefault(tuple(sorted(sides[(match_id, side)])), []).append((s, side, match_id))

    def decides(s):
        return s.bracket == "grand" and s.group == decider

    def score(s, side):
        if s.winner is None or not s.scored:
            return ("won" if s.through == side else "lost") + (" by DQ or forfeit" if s.winner is None else "")
        return f"{s.score1}-{s.score2}" if side == 1 else f"{s.score2}-{s.score1}"

    runs = []
    for team, path in paths.items():
        if not any(s.bracket == "losers" and s.winner == side for s, side, _ in path):
            continue  # no run
        path = in_order(path, first, decider)
        last, _, last_id = path[-1]
        path = [(s, side, match_id) for s, side, match_id in path if s.bracket and (
            s.winner or decides(s) or (match_id == last_id and s.through != side))]
        streak = []
        for i, (s, side, match_id) in enumerate(path + [(None, None, None)]):
            bracket = s.bracket if s else None
            if bracket == "losers" and s.winner == side:
                streak.append(s)
                continue
            if streak:  # the set after a run, or none, says how it ended
                against = tuple(sorted(sides.get((match_id, 3 - side), ()))) if s else None
                grand = []
                if s and decides(s):
                    grand = [(g, sd) for g, sd, _ in path[i:] if g.through]  # its sets are the side's last
                    took = [g.through == sd for g, sd in grand]  # nothing, for a forfeit that names no winner
                    how = "unknown" if not took else "lost_final" if not took[0] else "won" if took[-1] else "lost_reset"
                elif s and s.winner is None:
                    how = "disqualified"
                elif bracket == "losers":
                    how = "lost_in_losers"
                else:
                    how, against = "went_on" if last.group != streak[-1].group else "unknown", None
                runs.append(LosersRun(team, event_id, date, mode, len(streak), streak[0].name, streak[-1].name,
                                      len({x.group for x in streak}), how, against,
                                      ", ".join(score(g, sd) for g, sd in grand) or None))
                streak = []
    return runs


def last_sets(query, tools, player_id, top=None, mode=None, year=None, since=None, until=None, event=None, region=None):
    """The last set a player played at each event, with the opponents: for a win, the set that won it. Asked for the
    last set of each of Raydish's wins with the opponent, the model took MAX(round_number), which starts again in every
    bracket, and named opponents from the pools (2026-12-29). The order is in_order's, as for losers_runs."""
    player, name, given = person(tools, player_id)
    top = None if top is None else whole(top, "top")
    mode = None if mode is None else one_mode(mode)
    narrow = narrowing(tools, year, since, until, event, region)
    if narrow.found and not narrow.found.usable:
        return unanswered("last_sets", narrow.found, query)
    where, scope = conditions(mode, narrow)
    where = [f"r.player_id = {player}"] + ([f"r.placement <= {top}"] if top else []) + where
    results = query.rows("SELECT r.event_id, r.start_date, r.tournament_name, r.event_name, r.mode, r.format, r.placement"
                         f" FROM v_results r WHERE {' AND '.join(where)} ORDER BY r.start_time DESC, r.mode")
    ids = ", ".join(quoted(r[0]) for r in results) or "NULL"
    columns = ("m.event_id, m.match_id, m.bracket_group, m.bracket_side, m.round_number, m.round_name, m.start_time,"
               " m.winner_side, COALESCE(m.winner_side, m.reported_winner_side), m.side1_score, m.side2_score, m.is_scored")
    paths, finals = {}, {}
    for event_id, match_id, *rest, side in query.rows(
            f"SELECT {columns}, mp.side FROM players i JOIN match_players mp ON mp.player_id = i.player_id"
            f" JOIN matches m ON m.match_id = mp.match_id WHERE i.canonical_id = {player} AND m.event_id IN ({ids})"
            " AND (m.winner_side IS NOT NULL OR m.is_no_contest = 1)"):
        paths.setdefault(event_id, []).append((BracketSet._make(rest), side, match_id))
    for event_id, match_id, *rest in query.rows(
            f"SELECT {columns} FROM matches m WHERE m.event_id IN ({ids}) AND m.bracket_side = 'grand'"):
        finals.setdefault(event_id, {})[match_id] = BracketSet._make(rest)
    first = dict(query.rows("SELECT m.bracket_group, MIN(m.start_time) FROM matches m"
                            f" WHERE m.event_id IN ({ids}) GROUP BY m.bracket_group"))

    ended = {}  # event_id: the last set played, its side and ID, whether it's a reset, and whether a DQ or forfeit came after
    for event_id, path in paths.items():
        path = in_order(path, first, last_bracket(finals.get(event_id, {}), first))
        played = [entry for entry in path if entry[0].winner]
        if played:
            s, side, match_id = played[-1]
            reset = s.bracket == "grand" and any(p.bracket == "grand" and p.group == s.group for p, _, _ in played[:-1])
            ended[event_id] = (s, side, match_id, reset, path[-1][2] != match_id)
    others = {}
    for match_id, side, pid in query.rows(
            "SELECT DISTINCT mp.match_id, mp.side, p.canonical_id FROM match_players mp JOIN players p ON p.player_id ="
            f" mp.player_id WHERE mp.match_id IN ({', '.join(quoted(e[2]) for e in ended.values()) or 'NULL'})"):
        others.setdefault((match_id, side), []).append(pid)

    names, rows, after, absent, missing = tools.resolver.names, [], [], [], []
    for event_id, date, tournament, event_said, counts_as, form, placement in results:
        label = event_name(tournament, event_said)
        if event_id not in ended:
            (absent if event_id in paths else missing).append(f"{label} ({counts_as})")
            continue
        s, side, match_id, reset, no_contest = ended[event_id]
        against = sorted(others.get((match_id, 3 - side), []), key=lambda p: str(names.get(p, p)).casefold())
        mine, theirs = ((s.score1, s.score2) if side == 1 else (s.score2, s.score1)) if s.scored else (None, None)
        if no_contest:
            after.append(f"{label} ({counts_as})")
        rows.append([date, label, f"{counts_as} (crew battle)" if form == "crew_battle" else counts_as, placement,
                     f"{s.name} (the reset)" if reset and "reset" not in (s.name or "").casefold() else s.name,
                     " / ".join(str(names.get(p, p)) for p in against), against, "won" if s.winner == side else "lost",
                     mine, theirs])
    shown = list(rows)
    while tokens(json.dumps(shown, ensure_ascii=False)) > LAST_SETS_BUDGET:
        shown.pop()
    notes = ((narrow.found.notes + status_notes(query, narrow.found.events)) if narrow.found else []) + narrow.notes
    if given != player:
        notes.append(merged(given, player, name))
    notes.append(f"Each row is the last set {name} played at that event, from their side: at an event they won, the set"
                 " that won it; at any other, usually the one that put them out. player_games and opponent_games are its games.")
    if any(r[5] == "crew_battle" for r in results if r[0] in ended):
        notes.append("In a crew battle, the opponents are the whole crew. Say so.")
    if len(shown) < len(rows):
        notes.append(f"Only the newest {len(shown)} of {len(rows)} are shown: say so, or narrow with a year or a window.")
    for events, said in ((after, "A DQ or a forfeit came after the last set played at {}: the event ended for {name} on"
                                 " that, not on the set shown. Say so."),
                         (absent, "{name} was a no-show at {}: placed, but every set there was a DQ or a forfeit, so no"
                                  " set was played and it isn't listed. Say so."),
                         (missing, "The data has no sets of {name}'s at {}, so it isn't listed. Say so.")):
        if events:
            some = joined(events[:DQS_NAMED]) + (f" and {len(events) - DQS_NAMED} more" if len(events) > DQS_NAMED else "")
            notes.append(said.format(some, name=name))
    if not results:
        notes.append(f"{name} has no such result in the data.")
    return observation("last_sets", scope, notes, [
        table(f"{name}'s last set at each event{f' among their {cut(top)}' if top else ''}, newest first",
              ["date", "event", "mode", "placement", "round", "opponent", "opponent_id", "result", "player_games",
               "opponent_games"], shown) if shown else None], query.ran,
        player={"player_id": player, "name": name}, event=narrow.found and narrow.found.about)


def losers_runs(query, tools, top=5, mode=None, player_id=None, ended=None, year=None, since=None, until=None,
                event=None, region=None):
    """Runs through the losers' bracket, the longest first: a side's losers sets won in a row at one event, every
    phase included (a pool's losers bracket can lead into the next phase's), each with how it ended (all_runs). Live,
    "who has the longest lower bracket run who ended up losing in grand finals reset?" was answered that the data has
    no bracket paths (2026-12-21): that day's build kept the rounds, but no view had them."""
    top = whole(top, "top")
    mode = None if mode is None else one_mode(mode)
    end = None if ended is None else ending(ended)
    narrow = narrowing(tools, year, since, until, event, region)
    if narrow.found and not narrow.found.usable:
        return unanswered("losers_runs", narrow.found, query)
    player, name, given = person(tools, player_id) if player_id is not None else (None, None, None)
    within = None
    for ids in ([set(narrow.region[1])] if narrow.region else []) + (
            [{e["event_id"] for e in narrow.found.events}] if narrow.found else []):
        within = ids if within is None else within & ids
    runs = [r for r in all_runs(tools.path, query.ran)
            if (not mode or r.mode == mode) and (not player or player in r.team) and (not end or r.how == end)
            and (within is None or r.event_id in within) and (not narrow.year or r.date[:4] == str(narrow.year))
            and (not narrow.since or r.date >= narrow.since) and (not narrow.until or r.date <= narrow.until)]
    names = tools.resolver.names

    def named(team):
        return " / ".join(str(names.get(p, p)) for p in sorted(team, key=lambda p: str(names.get(p, p)).casefold()))

    runs.sort(key=lambda r: (-r.wins, r.date or ""))
    cut = next((i for i, r in enumerate(runs) if i >= top and r.wins != runs[i - 1].wins), len(runs))
    runs = sorted(runs[:cut], key=lambda r: (-r.wins, r.date or "", named(r.team).casefold()))  # names for the kept only
    rows, rank = [], 0
    for i, r in enumerate(runs, 1):
        rank = i if i == 1 or r.wins != runs[i - 2].wins else rank
        if rank > top:
            break
        rows.append([rank, named(r.team), sorted(r.team), tools.events.events.get(r.event_id, {}).get("name", r.event_id),
                     r.date, r.mode, r.wins, r.first_round, r.last_round, r.brackets, ENDINGS[r.how],
                     named(r.against) if r.against else None, r.final])
    listed, left = ties(rows)
    notes = ((narrow.found.notes + status_notes(query, narrow.found.events)) if narrow.found else []) + narrow.notes
    if given != player:
        notes.append(merged(given, player, name))
    notes.append("A run is a side's losers' bracket sets won in a row at one event, every phase included (a pool's"
                 " losers' bracket can lead into the next phase's, and brackets counts them). DQs and forfeits are"
                 " neither wins nor losses: a run passes over one the side got through and ends with one that put it"
                 " out. Crew battles are left out. ended is how the run ended, ended_against who the side met then, and"
                 " grand_final the grand final's scores from the run's side, its reset second. Say what a run counts.")
    if left:
        notes.append(f"Past {RANKED_AT_MOST} rows a tie isn't split, so {sum(len(g) for g in left)} more runs are counted"
                     " but not listed.")
    if len({row[0] for row in listed}) < len(listed):
        notes.append("Runs on the same rank are tied: give them the same place.")
    if not listed:
        notes.append("No run through the losers' bracket here fits.")
    title = (f"{name}'s runs through the losers' bracket" if player else "runs through the losers' bracket") + (
        f" that {'won the event from there' if end == 'won' else ENDINGS[end]}" if end else "") + ", the longest first"
    columns = ["rank", "players", "player_ids", "event", "date", "mode", "losers_wins", "first_round", "last_round",
               "brackets", "ended", "ended_against", "grand_final"]
    return observation("losers_runs", ", ".join([SCOPE, mode or "1v1 and 2v2", "crew battles left out", *narrow.said]),
                       notes, [table(title, columns, listed) if listed else None], query.ran,
                       player=player and {"player_id": player, "name": name}, event=narrow.found and narrow.found.about)


TEMPLATES = {t.name: t for t in (
    Template(
        "event_results",
        "An official event's results: its winners, or its top N with top, a team's players together and every tie"
        " included, with the events' event_ids, dates, modes, statuses (not held, placements unreliable) and bracket links."
        " Use it for who won an event, its top 8, when it was held or where its bracket is. Give the event's name as"
        " the question writes it, with its year, region and mode if the question has them ('winters 2023 na 1v1',"
        " 'bcx 2022', 'worlds'): the tool finds the events itself.",
        {"event": {"type": "string", "description": "the event's name as the question writes it"},
         "top": {"type": "integer", "description": "how many places to return: 1 for the winners (the default), 8 for"
                                                   " the top 8"}},
        ("event",), event_results),
    Template(
        "player_results",
        "One player's results at official events: how many, by mode (1st, 2nd and 3rd places, medals, top 8s, the"
        " best), the first and the latest, and the list. With no top it's the player's whole record in one call, with"
        " how many times each placement happened and the results at their best placement (ties included): use it so"
        " for a player's stats, record, profile or card, their best placement and where, or how often they placed"
        " each way. Use top for their wins, titles or majors alone (top 1),"
        " medals (top 3) or top 8s (top 8), and narrow it to a mode, a year, a time window (since, until), a region, or"
        " an event or series ('worlds', 'bcx 2024') when the question does."
        " It marks the events they DQ'd from, as a no-show or after playing: use it with the event for whether they DQ'd"
        " there. played_only leaves out the no-shows, for a question that doesn't count DQs."
        " With top, it counts only those results, not the player's whole record.",
        {"player_id": {"type": "integer", "description": "the player's player_id, from resolve_player"},
         "top": {"type": "integer", "description": "keep results placed this or better: 1 for wins, 3 for medals, 8 for"
                                                   " top 8s; leave out for every result"},
         "mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "one mode only; leave out for both"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"},
         "played_only": {"type": "boolean", "description": "true leaves out the events where they never played a set (DQs,"
                                                           " no-shows); leave out to count them, marked"}},
        ("player_id",), player_results),
    Template(
        "team_results",
        "One player's 2v2 results with partners at official events. With partner_id, the two players' events together:"
        " how many, their wins, medals, top 8s and best placement together, the first and the latest, and each event."
        " Without it, each partner the player has had, with those figures, the most events together first. Use it for"
        " how two players did as a team, how many events they won together, or who a player has played with in 2v2,"
        " and narrow it to a year, a time window, a region, or an event or series, when the question does.",
        {"player_id": {"type": "integer", "description": "the player's player_id, from resolve_player"},
         "partner_id": {"type": "integer", "description": "the partner's player_id, from resolve_player; leave out for"
                                                          " every partner"},
         "mode": {"type": "string", "enum": ["2v2"], "description": "2v2, the only mode partners have: it can be left"
                                                                    " out"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"}},
        ("player_id",), team_results),
    Template(
        "head_to_head",
        "Two players against each other at official events: the first player's 1v1 record against the other in sets"
        " (wins, losses, games), each 1v1 set between them with its winner and score, and whether they met in 2v2. It"
        " counts sets, not placements: for where they placed at the same events, such as how often one finished behind"
        " the other, use run_sql on v_results. Use it for a head-to-head, a rivalry, or one player's record or history"
        " against another, with the player the question asks about first, narrowed to a year, a time window, a region"
        " or an event when the question is.",
        {"player_id": {"type": "integer", "description": "the first player's player_id, from resolve_player: the record"
                                                         " is theirs"},
         "opponent_id": {"type": "integer", "description": "the other player's player_id, from resolve_player"},
         "mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "1v1 alone (the record and each set) or 2v2"
                                                                           " alone (their teams' meetings); leave out"
                                                                           " for both"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"}},
        ("player_id", "opponent_id"), head_to_head),
    Template(
        "team_head_to_head",
        "Two 2v2 teams against each other at official events: the first team's record against the other in sets"
        " (wins, losses, games) and each set between them with its winner and score, each pair on its own side. Use it"
        " for \"X and Y vs Z and W\", two duos' head-to-head, or how one team did against another, with the team the"
        " question asks about first. Without opponent_partner_id, the team's sets against that opponent with any"
        " partner, each naming the partner. head_to_head is for two players, not two teams.",
        {"player_id": {"type": "integer", "description": "a player of the first team, from resolve_player: the record is"
                                                         " this team's"},
         "partner_id": {"type": "integer", "description": "the first team's other player, from resolve_player"},
         "opponent_id": {"type": "integer", "description": "a player of the other team, from resolve_player"},
         "opponent_partner_id": {"type": "integer", "description": "the other team's second player, from resolve_player;"
                                                                  " leave out for the opponent with any partner"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"}},
        ("player_id", "partner_id", "opponent_id"), team_head_to_head),
    Template(
        "rank_players",
        "Players ranked by their wins (1st places), medals (top 3), top 8s, top 16s or top 32s at official events, every tie included:"
        " the top 5 is everyone ranked 5th or better. Each row has the player's count, its 1v1 and 2v2 split and its"
        " crew battles. Use it for who has the most wins, titles, majors, medals or top 8s, overall or in a mode, a"
        " year, a time window (since, until), a region, or an event or series ('worlds', 'bcx'). never_won leaves out"
        " the players who ever won an official event ('any'), or the events a name means ('worlds'): for the most top 8s"
        " without a win, or the best player who never won worlds. placement counts one exact place instead of by: the most 17ths, 33rds, 7ths or bronze"
         " medals (placement 3). Any other condition: use run_sql.",
        {"by": {"type": "string", "enum": list(BY), "description": "what to count: wins, medals, top8s, top16s or top32s; leave out with"
                                                                   " placement"},
         "placement": {"type": "integer", "description": "count one exact placement: 33 for the most 33rds, 2 for the most"
                                                         " 2nd places or silver medals, 3 for bronze; a top 32 is by"
                                                         " top32s, not placement 32"},
         "top": {"type": "integer", "description": "how many ranks to return: 5 (the default) is everyone ranked 5th or"
                                                   " better"},
         "mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "one mode only; leave out for both"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"},
         "never_won": {"type": "string", "description": "leave out the players who ever won: 'any' for an official"
                                                        " event, or an event or series name such as 'worlds'"}},
        (), rank_players),
    Template(
        "rank_pairs",
        "Pairs of players ranked at official events, each pair once, every tie included. of='opponents' (the default):"
        " the pairs with the most 1v1 sets between them, with each one's wins; with player_id, that player's most-played"
        " opponents, in 1v1 or, with mode 2v2, in 2v2 meetings between their teams. of='teammates': 2v2 partners ranked"
        " by their events together (by='events', the default), wins, medals or top8s together; with player_id, that"
        " player's partners. With player_id and by='record' (the most wins, then the fewest losses) or by='rate' (the"
        " best win rate, then the most sets): the player's own records against their opponents, with no minimum unless"
        " min_sets gives one, or with side='opponents' the other players' records against the player, by='rate' then"
        " among those with at least 5 sets unless min_sets says otherwise. Use it for the biggest"
        " rivalries, who has played whom the most, a player's most-played opponents, a player's best records, who has"
        " the best record against a player, whom a player lost to most, or the best duos, and narrow it to a year, a time window, a region or an event when the question"
        " does. Don't query v_head_to_head_1v1 for pairs: over every player it takes more than a minute.",
        {"of": {"type": "string", "enum": ["opponents", "teammates"], "description": "opponents (the default) or"
                                                                                     " teammates"},
         "by": {"type": "string", "enum": ["sets", "record", "rate", "events", "wins", "medals", "top8s"],
                "description": "opponents: sets (the default), or with player_id record (the most wins, then the"
                               " fewest losses) or rate (the best win rate); teammates: events (the default), wins,"
                               " medals or top8s"},
         "top": {"type": "integer", "description": "how many ranks to return: 5 (the default) is every pair ranked 5th"
                                                   " or better"},
         "mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "for opponents: 1v1 sets (the default), or"
                                                                           " 2v2 meetings, with player_id"},
         "player_id": {"type": "integer", "description": "one player's pairs only: their player_id, from resolve_player"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"},
         "min_sets": {"type": "integer", "description": "only pairs with at least this many sets between them, when the"
                                                        " question sets a minimum (side='opponents' with by='rate': 5 unless given)"},
         "side": {"type": "string", "enum": ["player", "opponents"],
                  "description": "with player_id and by record or rate: the player's own records (the default), or"
                                 " the opponents' records against the player"},
         "partner_id": {"type": "integer", "description": "with player_id: the player's 2v2 partner, to rank the teams"
                                                         " the two faced together (by sets, record or rate)"}},
        (), rank_pairs),
    Template(
        "power_rankings",
        "The official Power Rankings (the Stats API's ranking by points, one snapshot, per region and mode): a region's"
        " top N in a mode, or each region's without region; with player_id, each ranking the player is in. Use it for"
        " who is ranked #1 or in the top 10 of a region, a player's PR or ranking, or who is best right now by the"
        " official ranking. It holds one date, so not who was ranked before, or for how long. Its regions are NA, EU, SA,"
        " SEA and MENA.",
        {"region": {"type": "string", "description": "na, eu, sa, sea or mena; leave out for every region"},
         "mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "1v1 (the default) or 2v2"},
         "top": {"type": "integer", "description": "how many ranks to return: 10 (the default)"},
         "player_id": {"type": "integer", "description": "one player's rankings: their player_id, from resolve_player"}},
        (), power_rankings),
    Template(
        "upsets",
        "Upsets at official events: sets the lower seed won (the higher initial seed number at that event, from its"
        " standings), the biggest seed difference first, every tie included, with both players' seeds and the score;"
        " a set without both seeds isn't judged. With player_id, that player's upset wins. In 1v1 over every event or"
        " narrowed to a year, a time window, a region or an event; in 2v2 for an event or a player. Use it for the"
        " biggest upsets, an event's upsets, or a player's biggest upset wins.",
        {"mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "1v1 (the default) or 2v2"},
         "top": {"type": "integer", "description": "how many ranks to return: 5 (the default)"},
         "player_id": {"type": "integer", "description": "one player's upset wins: their player_id, from resolve_player"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"}},
        (), upsets),
    Template(
        "player_sets",
        "One player's sets at official events, from their side: each set's event, date, opponent, result and score,"
        " oldest first, and how many they won and lost. result='lost' keeps the sets they lost, 'won' those they won."
        " In 1v1 (the default) or 2v2, narrowed to an event, a year, a time window or a region. Use it for whom a"
        " player beat or lost to at an event, or a player's sets there.",
        {"player_id": {"type": "integer", "description": "the player's player_id, from resolve_player"},
         "result": {"type": "string", "enum": ["won", "lost"], "description": "only the sets won, or lost; leave out"
                                                                            " for every set"},
         "mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "1v1 (the default) or 2v2"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"}},
        ("player_id",), player_sets),
    Template(
        "dominant_wins",
        "Official wins ranked by dominance, the decided rule: the fewest games lost across the run, then the fewest sets"
        " dropped, then the most games won; a run with any unscored set after every fully scored one; crew battles left"
        " out. by=\"sets\" ranks the longest runs to a win instead: the most sets the winner played, every phase and"
        " both brackets counted. flawless=true keeps every win without a dropped game. With player_id, that player's"
        " wins. A 2v2 team is one row. Use it for the most dominant win (overall, a player's, or at an event or series"
        " such as 'worlds'), who won without dropping a game, or the longest run to a win, narrowed to a mode, a year,"
        " a time window or a region when the question is.",
        {"top": {"type": "integer", "description": "how many ranks to return: 5 (the default)"},
         "mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "one mode only; leave out for both"},
         "player_id": {"type": "integer", "description": "one player's wins: their player_id, from resolve_player"},
         "flawless": {"type": "boolean", "description": "true for every win without a dropped game"},
         "by": {"type": "string", "enum": ["dominance", "sets"], "description": "dominance (the default), or sets: the"
                " longest runs to a win, the most sets played, every phase and both brackets counted"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"}},
        (), dominant_wins),
    Template(
        "win_streaks",
        "The longest win streaks: official events won in a row, consecutive 1st places among all the results a player has"
        " in one mode, with the first and last win, their dates and the result that ended the streak, every tie included."
        " With player_id, that player's streaks. Use it for the longest win streak, the most tournaments won in a row or"
        " consecutively, or whether a player ever won several in a row, narrowed to a mode, a year, a time window, a region"
        " or a series ('worlds') when the question is. It counts events won in a row, not sets, and not all wins"
        " (rank_players).",
        {"top": {"type": "integer", "description": "how many ranks to return: 5 (the default)"},
         "mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "one mode only; leave out for both, each"
                                                                            " counted apart"},
         "player_id": {"type": "integer", "description": "one player's streaks: their player_id, from resolve_player"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"}},
        (), win_streaks),
    Template(
        "longest_spans",
        "Players ranked by how long they've been placing at the top: the time from their first to their latest medal (top 3,"
        " the default), win, top 8, top 16 or top 32 at official events, with how many they have and the longest time"
        " between two of them. With player_id, that player's span. Use it for who has been at the top, winning or getting"
        " top 3s for the longest time, the longest careers at the top, or longevity, narrowed to a mode, a year, a time"
        " window, one or more regions or an event when the question is. The most wins or medals is rank_players, and wins"
        " in a row win_streaks.",
        {"by": {"type": "string", "enum": list(BY), "description": "the results a span runs between: medals (top 3, the"
                                                                   " default), wins, top8s, top16s or top32s"},
         "top": {"type": "integer", "description": "how many ranks to return: 5 (the default)"},
         "mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "one mode only; leave out for both"},
         "player_id": {"type": "integer", "description": "one player's: their player_id, from resolve_player"},
         "min_results": {"type": "integer", "description": "only players with at least this many of the results; only for a"
                                                           " minimum the question sets"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"}},
        (), longest_spans),
    Template(
        "losers_runs",
        "Runs through the losers' (lower) bracket at official events: a side's losers' bracket sets won in a row at one"
        " event, every phase included, the longest first and every tie included, with the round each run began and"
        " ended in, how it ended (won the event, lost the grand final reset, lost the grand final, lost in the losers'"
        " bracket, went out by a DQ or a forfeit, or went on to a later phase), against whom, and the grand final's"
        " scores. ended keeps the runs that ended one way; with player_id, that player's runs. It counts the losers'"
        " side alone: a whole run to a win, every set counted, is dominant_wins with by=\"sets\". Use it for the longest"
        " losers' runs, a player's runs, or who came through the losers' bracket to win, or forced a reset and lost it,"
        " narrowed to a mode, a year, a time window, a region or an event when the question is.",
        {"top": {"type": "integer", "description": "how many ranks to return: 5 (the default)"},
         "mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "one mode only; leave out for both"},
         "player_id": {"type": "integer", "description": "one player's runs: their player_id, from resolve_player"},
         "ended": {"type": "string", "enum": list(ENDINGS), "description": "only the runs that ended this way: won (won"
                   " the event), lost_reset (won the grand final's first set, then lost the reset), lost_final,"
                   " lost_in_losers, disqualified (went out by a DQ or a forfeit), went_on (to a later phase), or"
                   " unknown (the data doesn't show it)"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"}},
        (), losers_runs, needs_rounds=True),
    Template(
        "last_sets",
        "The last set a player played at each official event, newest first: its round, opponents, result and score, with"
        " the player's placement there. top=1 keeps the events they won, where it's the deciding set of the grand final."
        " Use it for whom a player beat in the final to win each of their titles, their winning or last sets, whom they"
        " lost to in the grand finals they lost (top=2), or who knocked them out of each event, narrowed to a mode, a"
        " year, a time window, a region or an event when the question is.",
        {"player_id": {"type": "integer", "description": "the player's player_id, from resolve_player"},
         "top": {"type": "integer", "description": "only events where they placed this or better: 1 for their wins; leave"
                                                   " out for every event"},
         "mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "one mode only; leave out for both"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"}},
        ("player_id",), last_sets, needs_rounds=True),
    Template(
        "rank_records",
        "Players ranked by how many tournaments they finished with one set record, such as 0-2: no set won and"
        " two lost, DQs not counted as sets. Every tie is included, with how many tournaments each player played. With"
        " player_id, that player's count and the tournaments. Use it for who went 0-2 (or 1-2, 2-2...) the most, who lost"
        " both their sets or finished last the most, how often a player went 0-2, or who went 0-2 at an event, narrowed to"
        " a mode, a year, a time window, a region or an event when the question is. It counts tournaments, not sets lost"
        " 2-0 in games.",
        {"record": {"type": "string", "description": "sets won and lost at the tournament: '0-2' for no win and two"
                                                     " losses; or 'last' for finishing last"},
         "top": {"type": "integer", "description": "how many ranks to return: 5 (the default)"},
         "mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "one mode only; leave out for both"},
         "player_id": {"type": "integer", "description": "one player's: their player_id, from resolve_player"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"}},
        ("record",), rank_records, needs_records=True),
    Template(  # needs_records: not offered on eval-v1, whose tools stay as they were measured
        "win_chain",
        "The shortest chain of 1v1 wins from one player to another at official events: the player beat someone, who beat"
        " someone, who beat the target, with each win's event, date and score. Use it for how many wins, match win degrees"
        " or degrees of separation one player is from another, or whether a player has beaten someone who has beaten the"
        " target. Only wins are links. For the distance to someone who has beaten the target, pass the target too: the"
        " result says that count.",
        {"player_id": {"type": "integer", "description": "the player the chain starts from: their player_id, from"
                                                         " resolve_player"},
         "target_id": {"type": "integer", "description": "the player the chain leads to: their player_id, from"
                                                         " resolve_player"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"}},
        ("player_id", "target_id"), win_chain, needs_records=True),
    Template(  # needs_records: not offered on eval-v1, as win_chain
        "notable_wins",
        "The best players one player has beaten at official events, 1v1 and 2v2 in a table each, ranked by the opponent's own"
        " official wins, medals and top 8s, with the sets won and lost against them and the latest set won: its event, date"
        " and score, and in 2v2 the team beaten and the partner. Use it for a player's notable, best, biggest or most"
        " impressive wins, or the best players they've beaten, narrowed to a mode, a year, a time window, a region or an"
        " event when the question is. Wins over a better seed are upsets, and tournaments won are player_results with top=1.",
        {"player_id": {"type": "integer", "description": "the player's player_id, from resolve_player"},
         "top": {"type": "integer", "description": "how many opponents in each mode: 5 (the default)"},
         "mode": {"type": "string", "enum": ["1v1", "2v2"], "description": "one mode only; leave out for both"},
         "year": {"type": "integer", "description": "one calendar year only, such as 2026"},
         "since": {"type": "string", "description": "only from this day on, included: 2025-10-01, 2025-10 or 2025"},
         "until": {"type": "string", "description": "only up to this day, included: 2024-12-31, 2024-12 or 2024"},
         "region": REGION,
         "event": {"type": "string", "description": "one event or series only: its name as the question writes it"}},
        ("player_id",), notable_wins, needs_records=True),
)}

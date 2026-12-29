"""Stat cards for an answer (docs/stat-cards-proposal.md, design B): built after the turn, from the app's own calls.

The turn's successful template calls say which players and event the answer is about. The cards' figures then come
from calling the template functions again with no top, year or event, so the model's arguments can't change them, and
from queries of the app's own: career earnings, top 32s, a 2v2 head-to-head's sets, and an event's sets between
its top 8 players. Nothing is read from
the model's text.

Cards, at most two per answer:
- head_to_head: two players' lifetime figures mirrored, and their record in each mode (1v1 sets; 2v2 sets with the two
  on opposite teams, from TWOS, counted as head_to_head counts its 2v2 meetings; both summed); followed by sets, their
  sets in both modes, each marked with its mode, which the page's mode switch filters;
- comparison: two players' lifetime figures, for a turn that called player_results for two players;
- lifetime: one player's, for a player_results call without year or event;
- teams: two 2v2 teams, each player's lifetime figures, and the teams' record against each other (2v2 sets with each
  team's two players on one side, from TEAMS); followed by sets, those sets. For a turn that called team_results for
  two partnerships with no players in common;
  For a turn that called team_head_to_head with four players, or whose question names four players who make two
  teams in the data (the pairing with the most events together, each pair partnered at least once), or that looked
  up one held 2v2 event (its winners against its runners-up);
- team: one partnership, each partner's lifetime figures and their 2v2 results together (team_results with no year or
  event), for a turn that called team_results for one;
- bracket for an event: its top 8 as a bracket, from the last bracket it was played in, for one held event whose
  bracket has a whole top 8 (bracket), or each of one tournament's 1v1 and 2v2 events ("bcx 2026"); else sets for a
  1v1 event: the sets between its top 8 players.

A missing value is None ("not recorded" on the page), never 0. With earnings off, cards have no "earnings" key and the
earnings query isn't run.
"""

import csv
import json
import re
import sqlite3
import urllib.parse
from pathlib import Path

import mentions
from templates import TEMPLATES, set_event
from tools import connect

MODES = ("1v1 and 2v2", "1v1", "2v2")
COUNTS = ("results", "first", "second", "third", "top8", "top32")
SCOPE = "All official events, regional championships included. 1v1 and 2v2 counted together unless you pick one."
CREW = "Crew battles count as 1v1."
EARNINGS = "SELECT earnings_usd, source, as_of FROM v_career_earnings WHERE player_id = ?"
# Top 32s by mode, counted on v_results as player_results counts its top 8s (here rather than as a player_results
# column, which would change the model's observations). Placements are bucketed (17, 25, 33 on start.gg;
# 22, 27, 32 on some Challengermode events), so <= 32 is the top 32 on both.
TOP32 = "SELECT mode, SUM(placement <= 32) FROM v_results WHERE player_id = ? GROUP BY mode"
EVENT_SETS = ("SELECT start_date, winner_name, winner_id, winner_placement, loser_name, loser_id, loser_placement,"
              " winner_games, loser_games, is_scored FROM v_sets_1v1 WHERE event_id = ? AND winner_placement <= 8"
              " AND loser_placement <= 8 ORDER BY start_date, start_time, match_id")
# Each 2v2 set with the two players on opposite teams, from the first player's side, with each one's partner: the
# meetings head_to_head counts (templates.head_to_head), listed. 0.1-0.3 s with the IDs as parameters.
PARTNER = ("(SELECT c.name FROM match_players mp JOIN players i ON i.player_id = mp.player_id"
           " JOIN players c ON c.player_id = i.canonical_id"
           " WHERE mp.match_id = {0}.match_id AND mp.side = {0}.side AND i.canonical_id <> {0}.player_id LIMIT 1)")
TWOS = ("SELECT a.start_date, e.tournament_name, e.event_name, a.won, a.games_won, a.games_lost, a.is_scored, "
        + PARTNER.format("a") + ", " + PARTNER.format("b") +
        " FROM v_match_results a JOIN v_match_results b ON b.match_id = a.match_id AND b.side <> a.side"
        " JOIN v_events e ON e.event_id = a.event_id"
        " WHERE a.player_id = ? AND b.player_id = ? AND a.mode = '2v2'"
        " ORDER BY a.start_date, a.start_time, a.match_id")
# Each 2v2 set with one team's two players on one side and the other's two on the other, from the first team's side:
# parameters (first team's partner, second team's player, second team's partner, first team's player). 0.1-0.5 s.
TEAMS = ("SELECT a.start_date, e.tournament_name, e.event_name, a.won, a.games_won, a.games_lost, a.is_scored"
         " FROM v_match_results a"
         " JOIN v_match_results a2 ON a2.match_id = a.match_id AND a2.side = a.side AND a2.player_id = ?"
         " JOIN v_match_results b ON b.match_id = a.match_id AND b.side <> a.side AND b.player_id = ?"
         " JOIN v_match_results b2 ON b2.match_id = a.match_id AND b2.side = b.side AND b2.player_id = ?"
         " JOIN v_events e ON e.event_id = a.event_id"
         " WHERE a.player_id = ? AND a.mode = '2v2' ORDER BY a.start_date, a.start_time, a.match_id")
BOARD = 10  # a leaderboard's most rows; the full list stays in the table under it


def ordinal_word(n):
    return f"{n}{'TH' if 11 <= n % 100 <= 13 else {1: 'ST', 2: 'ND', 3: 'RD'}.get(n % 10, 'TH')}" if isinstance(n, int) else str(n)


# One held 2v2 event's first and second place teams, each once.
FINALISTS = ("SELECT player_id, partner_id, placement FROM v_team_results WHERE event_id = ? AND placement <= 2"
             " AND player_id < partner_id ORDER BY placement, player_id")
# A question naming four players is about two teams only if it says so: "vs", "against", "2v2", "team", ...
TEAM_WORDS = re.compile(r"\b(vs?|versus|against|played|fought|faced|met|beat|2v2|2s|doubles|teams?|duos?)\b", re.I)
TOGETHER = "SELECT COUNT(*) FROM v_team_results WHERE player_id = ? AND partner_id = ?"  # a partnership's events
NARROWING = ("year", "event", "since", "until", "region")  # a call with any of these is about part of a career
TEAM_SCOPE = ("Each player's own figures: all official events, regional championships included, in the mode picked (2v2"
              " when the card opens).")
MOST = 2

# An event's sets in its elimination brackets, with each side's players in the platform's order (bracket)
BRACKET_SETS = (
    "SELECT m.match_id, m.bracket_group, m.bracket_side, m.round_number, m.side1_score, m.side2_score, m.winner_side,"
    " m.is_scored, m.dq_side, m.start_time,"
    " (SELECT group_concat(player_id) FROM (SELECT player_id FROM match_players WHERE match_id = m.match_id AND side = 1"
    " ORDER BY rowid)),"
    " (SELECT group_concat(player_id) FROM (SELECT player_id FROM match_players WHERE match_id = m.match_id AND side = 2"
    " ORDER BY rowid)), m.round_name"
    " FROM matches m WHERE m.event_id = ? AND m.bracket_side IS NOT NULL")
# The rounds a top 8 is drawn in, named as the broadcast names them, the last of each side last
WINNERS_ROUNDS = ("WINNERS QUARTER-FINAL", "WINNERS SEMI-FINAL", "WINNERS FINAL")
LOSERS_ROUNDS = ("TOP 8 ELIMINATION", "ELIMINATION QUARTER-FINAL", "ELIMINATION SEMI-FINAL", "ELIMINATION FINAL")
GRAND_ROUNDS = ("GRAND FINAL", "GRAND FINAL RESET")
# The tops a last bracket can be drawn from, by its last losers' rounds' sizes: a top 8, or a top 6 or 4 when an
# earlier phase decided the places below (the Royales: groups, then a top 4 bracket)
TOPS = ((8, [2, 2, 1, 1]), (6, [2, 1, 1]), (4, [1, 1]))
# An event and the official events in the standard format held within a week of it (figures.sibling)
SIBLINGS = ("SELECT event_id, tournament_name, event_name, start_date, mode, host, sgg_tournament_slug FROM v_events"
            " WHERE is_official = 1 AND (event_id = ? OR (format = 'standard' AND status IS NULL AND abs(start_time -"
            " (SELECT start_time FROM events WHERE event_id = ?)) <= 7 * 86400))")
ROOT = Path(__file__).resolve().parent.parent.parent
# A player's latest official results, for the lifetime card's recent placements: newest first, at most RECENT a mode.
RECENT = 5
LATEST = ("SELECT event_id, tournament_name, event_name, start_date, placement, mode FROM v_results"
          " WHERE player_id = ? AND placement IS NOT NULL ORDER BY start_date DESC, start_time DESC LIMIT 40")
EVENT_IMAGES = ROOT / "data" / "curated" / "event_images.csv"  # event_id -> its tournament's logo (ingest/event_images.py)
LEGENDS = ROOT / "data" / "curated" / "player_legends.csv"  # player_id,legend: mains, for cards only
ART = ROOT / "app" / "static" / "art" / "legends"  # manifest.json and one transparent WebP per legend


class Legends:
    """Which legend's art a card shows for a player: their main from player_legends.csv, if manifest.json lists it and
    its file exists. Anything else is None, and the card shows its fallback: a legend is never guessed. Read on each
    lookup, so edits to the files show without a restart. The agent never reads these files."""

    def __init__(self, mains=LEGENDS, art=ART):
        self.mains, self.art = Path(mains), Path(art)

    def of(self, player_id):
        try:
            with open(self.mains, encoding="utf-8", newline="") as f:
                legend = next((r["legend"].strip().lower() for r in csv.DictReader(f)
                               if r.get("player_id", "").strip() == str(player_id) and r.get("legend")), None)
            if not legend:
                return None
            entry = json.loads((self.art / "manifest.json").read_text(encoding="utf-8")).get("legends", {}).get(legend)
        except (OSError, ValueError, KeyError):
            return None
        if not entry or not entry.get("file") or not (self.art / entry["file"]).is_file():
            return None
        head = entry.get("head")
        return {"slug": legend, "url": f"art/legends/{entry['file']}", "name": entry.get("name") or legend,
                "head": f"art/legends/{head}" if head and (self.art / head).is_file() else None,
                "offset_x": entry.get("offset_x", 0), "offset_y": entry.get("offset_y", 0), "scale": entry.get("scale", 1)}


def observed(call):
    """A tool call's result as a dict, or None for one that didn't run or failed."""
    if not call.get("observation"):
        return None
    try:
        data = json.loads(call["observation"])
    except ValueError:
        return None
    return None if not isinstance(data, dict) or "error" in data else data


def arguments(call):
    value = call.get("arguments")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def table_with(observation, *columns):
    """The first table holding all these columns."""
    for t in observation.get("tables", []):
        if all(c in t.get("columns", []) for c in columns):
            return t
    return None


def calls(trace, name):
    """(arguments, result) for the turn's successful calls of one tool, in order."""
    return [(arguments(c), data) for s in trace.get("steps", []) for c in s.get("tool_calls", [])
            if c.get("name") == name for data in [observed(c)] if data]


class EventImages:
    """Which events have a logo (data/curated/event_images.csv, from ingest/event_images.py), read again when the file
    changes. Each logo is served by the app (main.py, /api/event-image), never from the platform's own address."""

    def __init__(self, path=EVENT_IMAGES):
        self.path, self.stamp, self.files = path, None, {}

    def file(self, event_id):
        try:
            stamp = self.path.stat().st_mtime
        except OSError:
            return None
        if stamp != self.stamp:
            with self.path.open(encoding="utf-8", newline="") as f:
                self.files = {r["event_id"]: r["file"] for r in csv.DictReader(f) if r.get("file")}
            self.stamp = stamp
        return self.files.get(event_id)

    def url(self, event_id):
        return f"api/event-image?id={urllib.parse.quote(event_id, safe='')}" if self.file(event_id) else None


class Cards:
    """Builds the cards for a trace. tools: react.Tools (the snapshot's path and resolvers); earnings: whether cards show
    career earnings."""

    def __init__(self, tools, earnings=True, legends=None, images=None, sources=None):
        """sources: the earnings sources cards may show (v_career_earnings.source), or None for every one; a public
        page shows only the Stats API's, which DATA.md's permission covers."""
        self.tools, self.earnings, self.legends, self.sources = tools, earnings, legends or Legends(), sources
        self.images = images or EventImages()

    def call(self, name, args):
        out = TEMPLATES[name].call(self.tools, args)
        return None if "error" in out else out

    def query(self, sql, params):
        db = connect(self.tools.path, 30)
        try:
            return db.execute(sql, params).fetchall()
        finally:
            db.close()

    # The figures

    def lifetime(self, player_id):
        """One player's lifetime figures, from player_results with no top, year or event."""
        out = self.call("player_results", {"player_id": player_id})
        if out is None:
            return None
        summary = table_with(out, "mode", "first", "second", "third", "top8")
        if summary is None:
            return None
        columns = summary["columns"]
        modes = {}
        for row in summary.get("rows") or []:
            cells = dict(zip(columns, row))
            modes[cells["mode"]] = {k: cells.get(k) for k in COUNTS}
        if "top32" not in columns and modes:  # the app's own count (TOP32), the combined row their sum
            top32 = dict(self.query(TOP32, (player_id,)))
            for mode, m in modes.items():
                m["top32"] = sum(top32.get(x) or 0 for x in ("1v1", "2v2")) if mode == "1v1 and 2v2" else top32.get(mode) or 0
        ends = table_with(out, "which", "date")
        dates = sorted(d for d in (dict(zip(ends["columns"], r)).get("date") for r in ends.get("rows") or []) if d) if ends else []
        player = out.get("player") or {}
        card = {"player_id": player.get("player_id", player_id), "name": player.get("name"), "modes": modes,
                "top32": bool(modes), "crew": any("crew battle" in n for n in out.get("notes", [])),
                "first": dates[0] if dates else None, "latest": dates[-1] if dates else None,
                "legend": self.legends.of(player.get("player_id", player_id)),
                "recent": self.recent(player.get("player_id", player_id))}
        if self.earnings:
            found = [f for f in self.query(EARNINGS, (card["player_id"],)) if not self.sources or f[1] in self.sources]
            card["earnings"] = ({"amount": found[0][0], "source": found[0][1], "as_of": found[0][2]} if found
                                else {"amount": None, "source": None, "as_of": None})
        return card

    def recent(self, player_id):
        """A player's latest RECENT official results in each mode and in both, newest first, each with its event, date,
        placement and logo (None: the card draws a badge)."""
        rows = [{"event_id": r[0], "event": set_event(r[1], r[2]), "date": r[3], "placement": r[4], "mode": r[5],
                 "image": self.images.url(r[0])} for r in self.query(LATEST, (player_id,))]
        return {"1v1 and 2v2": rows[:RECENT], **{m: [r for r in rows if r["mode"] == m][:RECENT] for m in ("1v1", "2v2")}}

    def scope(self, players):
        return SCOPE + (" " + CREW if any(p["crew"] for p in players) else "")

    def team_scope(self, players):
        return TEAM_SCOPE + (" " + CREW if any(p["crew"] for p in players) else "")

    def head_to_head(self, player_id, opponent_id):
        out = self.call("head_to_head", {"player_id": player_id, "opponent_id": opponent_id})
        players = [self.lifetime(player_id), self.lifetime(opponent_id)]
        if out is None or None in players:
            return []
        record = table_with(out, "wins", "losses", "games_won")
        r = dict(zip(record["columns"], record["rows"][0])) if record and record.get("rows") else {}
        a, b = players
        ones = {"wins": r.get("wins"), "losses": r.get("losses"), "sets": r.get("sets"),
                "games_won": r.get("games_won"), "games_lost": r.get("games_lost"), "unscored": r.get("unscored_sets") or 0}
        twos_rows = self.query(TWOS, (a["player_id"], b["player_id"]))
        twos = tally(twos_rows)
        card = {"kind": "head_to_head", "players": players, "scope": self.scope(players), "record": ones,
                "records": {"1v1": ones, "2v2": twos, "1v1 and 2v2": combined(ones, twos)},
                "record_scope": out.get("scope")}
        found = table_with(out, "winner_id", "winner_games", "loser_games")
        names = {a["player_id"]: a["name"], b["player_id"]: b["name"]}
        listed = found.get("rows") if found else []
        singles = None if listed is None else [
            {"date": c["date"], "event": c.get("event"), "mode": "1v1", "first_won": c["winner_id"] == a["player_id"],
             "winner": names.get(c["winner_id"], c.get("winner")),
             "loser": next(n for i, n in names.items() if i != c["winner_id"]) if c["winner_id"] in names else None,
             "winner_games": c["winner_games"], "loser_games": c["loser_games"]}
            for c in (dict(zip(found["columns"], row)) for row in listed)]
        doubles = [team_set(row, a["name"], b["name"]) for row in twos_rows]
        if not singles and not doubles and listed is not None:
            return [card]
        totals = {"1v1": (found.get("row_count") or len(listed or [])) if found else 0, "2v2": len(doubles)}
        sets = None if singles is None else sorted(singles + doubles, key=lambda s: s["date"] or "")  # stable sort
        return [card, {"kind": "sets", "title": f"Sets between {a['name']} and {b['name']}", "sets": sets,
                       "sides": [a["name"], b["name"]], "legends": [[a.get("legend")], [b.get("legend")]],
                       "total": totals["1v1"] + totals["2v2"], "totals": totals, "modes": True,
                       "scope": "Official sets between them, newest first: 1v1 sets with one player a side, and 2v2 sets"
                                " with the two on opposite teams. DQs, forfeits and ties left out."}]

    # A list answer as a leaderboard (broadcast.js, leaderboardFrame): rank_players, power_rankings, event_results with
    # a top, and rank_pairs' teammates. Each row: its rank or placement, the players (one, or a team's two) with their
    # legends, the figure ranked by and its unit, and any small figures beside it. At most BOARD rows are drawn.

    def names(self, ids):
        """Each player's name, by ID, in order."""
        found = dict(self.query(f"SELECT player_id, name FROM players WHERE player_id IN ({', '.join('?' * len(ids))})",
                                tuple(ids))) if ids else {}
        return [found.get(i, str(i)).strip(" |") or found.get(i, str(i)) for i in ids]  # "Zen |": an empty team tag

    def leaderboard(self, name, args, out):
        """The leaderboard card for one list tool's result, or None when it isn't a list this card draws."""
        mode = str(args.get("mode") or "").lower()
        mode = mode if mode in ("1v1", "2v2") else ""
        rows, title, unit, event = [], None, None, None

        def row(rank, ids, names, value, extra=None):
            ids = [i for i in ids if i is not None]
            return {"rank": rank, "names": names, "player_ids": ids, "legends": [self.legends.of(i) for i in ids],
                    "value": value, "extra": extra}

        if name == "rank_players":
            t = table_with(out, "rank", "player", "player_id")
            by = next((c for c in (t or {}).get("columns", []) if c in ("wins", "medals", "top8s", "top16s", "top32s")
                       or c.startswith("placed ")), None)
            if not t or not by:
                return None
            unit = "TIMES" if by.startswith("placed ") else {"wins": "WINS", "medals": "MEDALS"}.get(by, f"TOP {by[3:].upper()}")
            what = f"{by.removeprefix('placed ').upper()} PLACES" if unit == "TIMES" else unit
            for r in t.get("rows") or []:
                c = dict(zip(t["columns"], r))
                rows.append(row(c["rank"], [c["player_id"]], [c["player"]], c[by]))
            place = regions_said(args.get("region"))  # as the model wrote it: "na"
            title = f"MOST OFFICIAL {place}{(mode + ' ') if mode else ''}{what}{narrowed_said(args, out)}"
        elif name == "rank_records":
            t = table_with(out, "rank", "player", "player_id", "tournaments")
            by = next((c for c in (t or {}).get("columns", []) if c.startswith("went ") or c == "finished last"), None)
            if not by or args.get("player_id"):
                return None
            for r in t.get("rows") or []:
                c = dict(zip(t["columns"], r))
                rows.append(row(c["rank"], [c["player_id"]], [c["player"]], c[by], f"{c['tournaments']} TOURNAMENTS"))
            place = regions_said(args.get("region"))
            title = (f"MOST {place}{(mode + ' ') if mode else ''}{'LAST-PLACE' if by == 'finished last' else by.removeprefix('went ')} FINISHES"
                     + narrowed_said(args, out))
            unit = "TIMES"
        elif name == "longest_spans":
            t = table_with(out, "rank", "player", "player_id", "span_years", "first", "latest")
            by = next((c for c in (t or {}).get("columns", []) if c in ("wins", "medals", "top8s", "top16s", "top32s")), None)
            if not by or args.get("player_id"):
                return None
            what = {"wins": "WINS", "medals": "TOP 3S"}.get(by, f"TOP {by[3:].upper()}")
            for r in t.get("rows") or []:
                c = dict(zip(t["columns"], r))
                rows.append(row(c["rank"], [c["player_id"]], [c["player"]], c["span_years"],
                                f"{c[by]} {what}, {c['first'][:4]} TO {c['latest'][:4]}"))
            place = regions_said(args.get("region"))
            title = f"LONGEST SPAN OF {place}{(mode + ' ') if mode else ''}{what}{narrowed_said(args, out)}"
            unit = "YEARS"
        elif name == "power_rankings":
            t = table_with(out, "rank", "player", "points", "region")
            if not t:
                return None
            unit = "PTS"
            for r in t.get("rows") or []:
                c = dict(zip(t["columns"], r))
                rows.append(row(c["rank"], [c["player_id"]], [c["player"]], f"{c['points']:.1f}" if c.get("points") is not None else None,
                                f"{c.get('gold') or 0} GOLD · {c.get('silver') or 0} SILVER · {c.get('bronze') or 0} BRONZE"))
            regions = sorted({dict(zip(t["columns"], r))["region"] for r in t.get("rows") or []})
            modes = sorted({dict(zip(t["columns"], r))["mode"] for r in t.get("rows") or []})
            if len(regions) != 1 or len(modes) != 1:
                return None  # several regions' rankings: a table reads better
            title = f"{regions[0]} {modes[0].upper()} POWER RANKINGS"
        elif name == "event_results":
            t = table_with(out, "placement", "players", "player_ids", "event")
            events = {dict(zip(t["columns"], r))["event"] for r in (t or {}).get("rows") or []}
            if not t or len(events) != 1 or not args.get("top"):
                return None
            for r in t.get("rows") or []:
                c = dict(zip(t["columns"], r))
                ids = c["player_ids"] if isinstance(c["player_ids"], list) else [c["player_ids"]]
                names = self.names(ids)  # by ID: splitting "players" at " / " broke a name with a slash or a pipe
                rows.append(row(c["placement"], ids, names, ordinal_word(c["placement"])))
            title, unit = None, ""  # the page names it from the event, written short (broadcast.js, shortEvent)
            event = next(iter(events))
        elif name == "rank_pairs":
            t = table_with(out, "rank", "player", "partner", "player_id", "partner_id")
            by = next((c for c in ("wins", "medals", "top8s", "events") if c in (t or {}).get("columns", [])), None)
            if not t or str(args.get("of") or "").lower() not in ("teammates", "partners", "duos") or not by:
                return None
            want = str(args.get("by") or "events").lower()
            by = want if want in t["columns"] else by
            unit = {"wins": "WINS", "medals": "MEDALS", "top8s": "TOP 8S", "events": "EVENTS"}[by]
            for r in t.get("rows") or []:
                c = dict(zip(t["columns"], r))
                rows.append(row(c["rank"], [c["player_id"], c["partner_id"]], [c["player"], c["partner"]], c[by],
                                f"{c.get('events', 0)} EVENTS TOGETHER" if by != "events" else None))
            title = f"DUOS WITH THE MOST {regions_said(args.get('region'))}{unit} TOGETHER{narrowed_said(args, out)}"
        else:
            return None
        if not rows:
            return None
        return {"kind": "leaderboard", "title": title, "event": event, "top": args.get("top"), "unit": unit,
                "rows": rows[:BOARD], "total": len(rows), "scope": events_named(out) or "official events"}

    def event_sets(self, event):
        rows = self.query(EVENT_SETS, (event["event_id"],))
        sets = [{"date": r[0], "event": None, "winner": r[1], "loser": r[4],
                 "winner_games": r[7] if r[9] else None, "loser_games": r[8] if r[9] else None} for r in rows]
        return {"kind": "sets", "title": "Sets between top 8 players", "event": event["name"], "date": event["date"],
                "sets": sets, "total": len(sets),
                "scope": "The event's 1v1 sets in which both players placed top 8, by date as recorded. Not bracket"
                         " order: the data has no rounds."}

    def bracket(self, events, initial=None):
        """The bracket card for an answer about one event, or about one tournament's 1v1 and 2v2 events (events: as
        event_about gives them): each mode's bracket (one_bracket), so the page can switch between them. For an answer
        about one event, the same tournament's other mode is added when it has a bracket (sibling); the card opens on
        initial, the mode asked. None when the asked event, or every event, has no bracket."""
        events = list(events)
        asked = [self.one_bracket(e) for e in events]
        if not any(asked) or (len(events) == 1 and not asked[0]):
            return None
        if len(events) == 1:
            other = self.sibling(events[0])
            asked.append(self.one_bracket(other) if other else None)
        brackets = sorted((b for b in asked if b), key=lambda b: b["mode"])
        modes = [b["mode"] for b in brackets]
        return {"kind": "bracket", "brackets": brackets, "initial": initial if initial in modes else modes[0]}

    def one_bracket(self, event):
        """One event's top 8 as a bracket: the last four losers' rounds when they hold 2, 2, 1 and 1 sets, and the
        winners' rounds that lead to the same places (drawn_top). From its last bracket (the one with its grand
        final), joined to the pool before it when that bracket was the finals of a top 8 the pool began (BCX 2024's
        2v2: its top 16 pool played down to four, who played the finals in a bracket of their own); else the top 6 or
        4 its last bracket was, when an earlier phase decided the places below (the Royales: groups, then a top 4).
        Each round is ordered by who went on, so a set sits beside the sets it came from. None for an event with no
        such bracket, or a database built before sets kept their rounds."""
        try:
            rows = self.query(BRACKET_SETS, (event["event_id"],))
        except sqlite3.OperationalError:  # no round columns: eval-v1
            return None
        sets = [{"id": r[0], "group": r[1], "side": r[2], "round": r[3], "scores": (r[4], r[5]), "winner": r[6],
                 "scored": bool(r[7]), "dq": r[8], "start": r[9] or 0, "name": r[12] or "",
                 "players": tuple([int(i) for i in (ids or "").split(",") if i] for ids in (r[10], r[11]))} for r in rows]
        grand = [s for s in sets if s["side"] == "grand"]
        if not grand:
            return None
        opened = {}  # each bracket's first start, for a grand final with none: v_bracket_sets' in_last_bracket
        for s in sets:
            if s["start"]:
                opened[s["group"]] = min(s["start"], opened.get(s["group"], s["start"]))
        last = max(grand, key=lambda s: (s["start"] or opened.get(s["group"], 0), len(s["group"]), s["group"]))["group"]
        drawn, joined = drawn_top(sets, [last]), False
        if drawn and drawn["size"] < 8 and (pool := feeding_pool(sets, last)):
            whole = drawn_top(sets, [pool, last])
            if whole and whole["size"] == 8 and len(sides_shown(whole)) == 8:
                drawn, joined = whole, True
        if drawn is None:
            return None
        size, winners, losers, finals = drawn["size"], drawn["winners"], drawn["losers"], drawn["finals"]
        mine = [s for r in winners + losers for s in r] + finals
        ids = sorted({i for s in mine for side in s["players"] for i in side})
        name = {i: untagged(n) for i, n in zip(ids, self.names(ids))}  # the broadcast names a player without a tag

        def shown(s):
            sides = []
            for k in (0, 1):
                score = s["scores"][k]
                text = ("DQ" if s["dq"] in (k + 1, 0) else "" if not s["scored"] and s["winner"] is None
                        else ("W" if s["winner"] == k + 1 else "L") if not s["scored"] else str(score))
                sides.append({"name": " & ".join(name.get(i, str(i)) for i in s["players"][k]) or "?",
                              "player_ids": s["players"][k], "score": text})
            return {"sides": sides, "winner": (s["winner"] - 1) if s["winner"] in (1, 2) else None}
        mode = event.get("mode") or ("2v2" if any(len(side) > 1 for s in mine for side in s["players"]) else "1v1")
        where = ("the event's last two phases (the pool that fed its finals, then the finals' bracket)" if joined
                 else "the event's last bracket")
        earlier = "" if size == 8 else f" Its last bracket was its top {size}: the places below were decided earlier."
        return {"event": event.get("name"), "date": event.get("date"), "mode": mode, "size": size,
                "image": self.images.url(event["event_id"]),
                "winners": [[shown(s) for s in r] for r in winners], "winners_rounds": list(WINNERS_ROUNDS[-len(winners):]),
                "losers": [[shown(s) for s in r] for r in losers], "losers_rounds": list(LOSERS_ROUNDS[-len(losers):]),
                "grand": [shown(s) for s in finals], "grand_rounds": list(GRAND_ROUNDS[:len(finals)]),
                "scope": f"The top {size} of {where}, as played: the winners' side above, the"
                         f" elimination side below, scores in games.{earlier}"}

    def sibling(self, event):
        """The same tournament's event in the other mode, as event_about gives it, or None: a start.gg tournament's
        other event, or the Challengermode tournament named the same but for its mode, held within a week, in the
        standard format (never its crew battle or 3v3)."""
        rows = self.query(SIBLINGS, (event["event_id"], event["event_id"]))
        mine = next((r for r in rows if r[0] == event["event_id"]), None)
        if mine is None:
            return None
        for r in rows:
            if r[0] == mine[0] or r[4] == mine[4] or r[5] != mine[5]:
                continue
            same = r[6] == mine[6] if mine[5] == "SGG" else unmoded(r[1]) == unmoded(mine[1])
            if same:
                return {"event_id": r[0], "name": f"{r[1]} / {r[2]}" if r[2] else r[1], "date": r[3], "mode": r[4]}
        return None

    def team(self, player_id, partner_id):
        """One partnership: each partner's lifetime figures, and their results together from team_results."""
        out = self.call("team_results", {"player_id": player_id, "partner_id": partner_id})
        players = [self.lifetime(player_id), self.lifetime(partner_id)]
        if out is None or None in players:
            return None
        found = table_with(out, "events", "wins", "medals", "top8s")
        row = dict(zip(found["columns"], found["rows"][0])) if found and found.get("rows") else {}
        ends = table_with(out, "which", "date")
        dates = sorted(d for d in (dict(zip(ends["columns"], r)).get("date") for r in ends.get("rows") or []) if d) if ends else []
        together = {k: row.get(k, 0 if k != "best" else None) for k in ("events", "wins", "medals", "top8s", "best")}
        together.update(first=dates[0] if dates else None, latest=dates[-1] if dates else None)
        return {"kind": "team", "players": players, "together": together, "mode": "2v2",
                "scope": self.team_scope(players) + " Together: their 2v2 results with each other at official events."}

    def teams(self, first, second, about=None):
        """Two teams (each a (player_id, partner_id) pair): the four players' lifetime figures and the teams' 2v2 sets
        against each other, from the first team's side; then those sets."""
        players = [self.lifetime(p) for p in (*first, *second)]
        if None in players:
            return []
        rows = self.query(TEAMS, (first[1], second[0], second[1], first[0]))
        names = [" & ".join(p["name"] for p in players[:2]), " & ".join(p["name"] for p in players[2:])]
        card = {"kind": "teams", "teams": [players[:2], players[2:]], "names": names, "record": tally(rows),
                "mode": "2v2", "scope": self.team_scope(players) + f" The record: official 2v2 sets with {names[0]} on"
                                        f" one side and {names[1]} on the other, from the first team's side."
                                        + (f" {about}" if about else "")}
        if not rows:
            return [card]
        sets = [{"date": r[0], "event": set_event(r[1], r[2]), "mode": "2v2", "first_won": bool(r[3]),
                 "winner": names[0] if r[3] else names[1], "loser": names[1] if r[3] else names[0],
                 "winner_games": (r[4] if r[3] else r[5]) if r[6] else None,
                 "loser_games": (r[5] if r[3] else r[4]) if r[6] else None} for r in rows]
        return [card, {"kind": "sets", "title": f"Sets between {names[0]} and {names[1]}", "sets": sets,
                       "sides": names, "legends": [[p.get("legend") for p in players[:2]],
                                                   [p.get("legend") for p in players[2:]]],
                       "total": len(sets), "mode": "2v2",
                       "scope": "Official 2v2 sets between the two teams, newest first. DQs, forfeits and ties left out."}]

    def named_teams(self, question):
        """Two teams from a question naming four players, each confidently (mentions.named): the pairing with the most
        events together, each pair partnered at least once, the question's own order first among equals. None else."""
        if not question or self.tools is None or not TEAM_WORDS.search(question):
            return None
        found = mentions.named(question, self.tools.resolver, self.tools.events.words)
        ids = list(dict.fromkeys(out["candidates"][0]["player_id"] for _, out in found
                                 if out.get("status") == "confident" and out.get("candidates")))
        if len(ids) != 4:
            return None
        a, b, c, d = ids
        best = None
        for first, second in (((a, b), (c, d)), ((a, c), (b, d)), ((a, d), (b, c))):
            counts = [self.query(TOGETHER, pair)[0][0] for pair in (first, second)]
            if min(counts) and (best is None or sum(counts) > best[0]):
                best = (sum(counts), first, second)
        return best and best[1:]

    def final(self, event):
        """One held 2v2 event's winners against its runners-up, when exactly one team placed at each."""
        rows = self.query(FINALISTS, (event["event_id"],))
        first = [(r[0], r[1]) for r in rows if r[2] == 1]
        second = [(r[0], r[1]) for r in rows if r[2] == 2]
        if len(first) != 1 or len(second) != 1:
            return []
        return self.teams(first[0], second[0], about=f"Left: {event.get('name') or 'the event'}'s winners; right: its"
                                                       " runners-up. The record counts every official set between them.")

    # Choosing the cards

    def build(self, trace):
        """The cards for a turn (the module docstring), at most MOST."""
        if trace.get("outcome") != "answered":
            return []
        for args, out in calls(trace, "team_head_to_head"):
            four = [(out.get(k) or {}).get("player_id") for k in ("player", "partner", "opponent", "opponent_partner")]
            if None not in four and not any(args.get(k) for k in NARROWING):
                found = self.teams(tuple(four[:2]), tuple(four[2:]))
                if found:
                    return found[:MOST]
        named = self.named_teams(trace.get("question"))
        if named:
            found = self.teams(*named)
            if found:
                return found[:MOST]
        meetings = calls(trace, "head_to_head")
        if meetings:
            _, out = meetings[-1]
            ids = [(out.get("player") or {}).get("player_id"), (out.get("opponent") or {}).get("player_id")]
            if None not in ids:
                return self.head_to_head(*ids)[:MOST]
        cards = []
        pairs = []  # the partnerships the turn looked up, each once, in order
        for args, out in calls(trace, "team_results"):
            pair = ((out.get("player") or {}).get("player_id"), (out.get("partner") or {}).get("player_id"))
            if None not in pair and not any(args.get(k) for k in NARROWING) and set(pair) not in [set(q) for q in pairs]:
                pairs.append(pair)
        if len(pairs) >= 2 and not set(pairs[0]) & set(pairs[1]):
            found = self.teams(pairs[0], pairs[1])
            if found:
                return found[:MOST]
        if pairs:
            one = self.team(*pairs[0])
            if one:
                cards.append(one)
        players = list(dict.fromkeys(
            (out.get("player") or {}).get("player_id") for args, out in calls(trace, "player_results")
            if not args.get("year") and not args.get("event")))
        players = [p for p in players if p is not None]
        if len(players) >= 2:
            two = [self.lifetime(p) for p in players[:2]]
            if None not in two:
                cards.append({"kind": "comparison", "players": two, "scope": self.scope(two)})
        elif players:
            one = self.lifetime(players[0])
            if one:
                cards.append({"kind": "lifetime", "player": one, "scope": self.scope([one])})
        for _, out in calls(trace, "event_results"):
            events = table_with(out, "event_id", "mode", "status")
            rows = [dict(zip(events["columns"], r)) for r in (events.get("rows") or [])] if events else []
            if len(rows) == 1 and not rows[0]["status"]:
                about = event_about(rows[0])
                drawn = self.bracket([about], about["mode"])
                if drawn:
                    cards.append(drawn)
                elif rows[0]["mode"] == "1v1":
                    cards.append(self.event_sets(about))
                elif rows[0]["mode"] == "2v2" and not cards:
                    cards.extend(self.final(about))
                break
            if sorted(r["mode"] for r in rows) == ["1v1", "2v2"] and not any(r["status"] for r in rows):
                # one tournament's 1v1 and 2v2 events ("bcx 2026"): one card with both brackets, opening on the 1v1
                drawn = self.bracket([event_about(r) for r in rows], "1v1")
                if drawn:
                    cards.append(drawn)
                break
        board = self.board(trace)
        if board and not any(c["kind"] in ("lifetime", "comparison", "team", "teams") for c in cards):
            cards.insert(0, board)  # a list answer: the leaderboard first, an event's sets or final after it
        return cards[:MOST]

    LISTS = ("rank_players", "rank_records", "longest_spans", "power_rankings", "event_results", "rank_pairs")

    def board(self, trace):
        """The leaderboard for the turn's last list call that makes one (leaderboard), or None."""
        last = None
        for step in trace.get("steps", []):
            for call in step.get("tool_calls", []):
                data = observed(call) if call.get("name") in self.LISTS else None
                card = data and self.leaderboard(call["name"], arguments(call), data)
                last = card or last
        return last


def regions_said(value):
    """A call's region argument as a card's title has it: "NA, SA, EU " for 'na,sa,eu', "" for none."""
    return ", ".join(p.strip() for p in str(value).split(",")).upper() + " " if value else ""


def narrowed_said(args, out):
    """What else narrowed a list, for its card's title: " AT WORLDS", " IN 2025", " SINCE 2025-10". Asked who the GOAT
    is, the card of most wins at Worlds was titled MOST OFFICIAL WINS (2026-12-29). The event comes from the result: a
    call's event="all" narrows nothing."""
    year = str(args.get("year") or "")
    event = re.sub(r"\s+(1v1|2v2)s?$", "", str((out.get("event") or {}).get("name") or "").strip(), flags=re.I)
    won = args.get("never_won")
    return "".join([f" AT {event.upper()}" if event else "", f" IN {year}" if year.isdigit() else "",
                    f" SINCE {args['since']}" if args.get("since") else "",
                    f" UNTIL {args['until']}" if args.get("until") else "",
                    f", NEVER WON {'AN EVENT' if str(won).casefold() == 'any' else str(won).upper()}" if won else ""])


def events_named(out):
    """A list's scope with its events named: "at the 36 events the name means" says nothing on a card, which has no
    name to go by."""
    name = (out.get("event") or {}).get("name")
    return re.sub(r"at the (?:(\d+) )?events? the name means",
                  lambda m: f"at the {m[1]} events matching “{name}”" if m[1] else f"at “{name}”", out.get("scope") or "") if name else out.get("scope")


def event_about(row):
    """An event_results events row as the cards name an event."""
    return {"event_id": row["event_id"], "name": row.get("event"), "date": row.get("date"), "mode": row.get("mode")}


def unmoded(name):
    """A Challengermode tournament's name without its mode: "BCX 2026 - 2v2" is "bcx 2026"."""
    return re.sub(r"\s*-\s*(1v1|2v2)\s*$", "", name or "", flags=re.I).strip().lower()


def untagged(name):
    """A name without its team tag: "IRIS | Shade" is Shade."""
    return re.sub(r"^.*\s\|\s+", "", name).strip() or name


def drawn_top(sets, groups):
    """The top a bracket draws from the sets of the groups given, in the order they were played (a pool before the
    finals it fed): {"size", "winners", "losers", "finals"}, the last four losers' rounds when they hold 2, 2, 1 and 1
    sets (or the last three or two, for a top 6 or 4), and the winners' rounds that lead to the same places, from
    their quarter-finals only when all eight started there (at the end of a big bracket, a quarter-final's loser can
    go out before the top 8). Each round's sets in the order their winners went on. None when the rounds end in no
    top 8, 6 or 4."""
    def rounds(side):
        out = []
        for group in groups:  # round numbers start again in each group
            mine = [s for s in sets if s["group"] == group and s["side"] == side and s["round"] is not None]
            out += [sorted((s for s in mine if s["round"] == n), key=lambda s: (s["start"], s["id"]))
                    for n in sorted({s["round"] for s in mine})]
        return out
    winners, losers = rounds("winners"), rounds("losers")
    # as v_bracket_sets numbers them: start.gg gives a final and its reset one round number, and a few have no start time
    finals = sorted((s for s in sets if s["group"] == groups[-1] and s["side"] == "grand"),
                    key=lambda s: (s["round"] or 0, s["name"], s["id"]))
    size = next((n for n, tail in TOPS if [len(r) for r in losers[-len(tail):]] == tail), None)
    if size is None or not winners or len(winners[-1]) != 1 or len(finals) > 2:
        return None
    losers = losers[-len(dict(TOPS)[size]):]
    below = {frozenset(side) for r in losers for s in r for side in s["players"]}
    keep, most = 1, 4 if size == 8 else 2  # the winners' rounds whose every loser plays on in the drawn ones
    while (keep < len(winners) and len(winners[-keep - 1]) == 2 * len(winners[-keep]) <= most
           and lost(winners[-keep - 1]) <= below):
        keep += 1
    winners = winners[-keep:]
    for side in (winners, losers):
        for k in range(len(side) - 2, -1, -1):  # each round in the order its winners went on
            side[k] = went_on(side[k], side[k + 1])
    return {"size": size, "winners": winners, "losers": losers, "finals": finals}


def feeding_pool(sets, last):
    """The group every side of a last bracket played its latest set in before it, when that's one group: the pool
    that fed those finals. None when they came from several pools, or some from none."""
    sides = {frozenset(side) for s in sets if s["group"] == last for side in s["players"]}
    latest = {}
    for s in sets:
        for side in s["players"]:
            team = frozenset(side)
            if s["group"] != last and team in sides and s["start"] >= latest.get(team, (-1, None))[0]:
                latest[team] = (s["start"], s["group"])
    pools = {group for _, group in latest.values()}
    return pools.pop() if len(latest) == len(sides) and len(pools) == 1 else None


def sides_shown(drawn):
    """The sides a drawn top shows, each as the set of its players."""
    return {frozenset(side) for r in drawn["winners"] + drawn["losers"] for s in r for side in s["players"]}


def lost(sets):
    """The sides that lost a round's sets, each as the set of its players: a disqualified side too (a DQ's set has
    no winner)."""
    out = set()
    for s in sets:
        if s["winner"] in (1, 2):
            out.add(frozenset(s["players"][2 - s["winner"]]))
        elif s["dq"] is not None:
            out |= {frozenset(s["players"][k]) for k in (0, 1) if s["dq"] in (k + 1, 0)}
    return out


def went_on(sets, after):
    """A round's sets in the order the next round's sides came from them: a set whose winner plays in the next
    round's first set, on its first side, comes first. Sets it can't place keep their order, at the end."""
    def won(s):
        return set(s["players"][s["winner"] - 1]) if s["winner"] in (1, 2) else set()
    out = []
    for nxt in after:
        for side in nxt["players"]:
            found = next((s for s in sets if s not in out and won(s) & set(side)), None)
            if found:
                out.append(found)
    return out + [s for s in sets if s not in out]


def tally(rows):
    """A record from TWOS rows, from the first player's side, in the 1v1 record's shape."""
    scored = [r for r in rows if r[6]]
    wins = sum(1 for r in rows if r[3])
    return {"wins": wins, "losses": len(rows) - wins, "sets": len(rows),
            "games_won": sum(r[4] for r in scored) if scored else None,
            "games_lost": sum(r[5] for r in scored) if scored else None, "unscored": len(rows) - len(scored)}


def combined(*records):
    """Records summed; games summed over the records that have them, None when none does."""
    out = {k: sum(r.get(k) or 0 for r in records) for k in ("wins", "losses", "sets", "unscored")}
    for k in ("games_won", "games_lost"):
        known = [r[k] for r in records if r.get(k) is not None]
        out[k] = sum(known) if known else None
    return out


def team_set(row, first, second):
    """A TWOS row as a set of the list: each side named as its two players."""
    date, tournament, event, won, games_won, games_lost, scored, partner, opposing = row
    mine = f"{first} & {partner}" if partner else first
    theirs = f"{second} & {opposing}" if opposing else second
    return {"date": date, "event": set_event(tournament, event), "mode": "2v2", "first_won": bool(won),
            "winner": mine if won else theirs, "loser": theirs if won else mine,
            "winner_games": (games_won if won else games_lost) if scored else None,
            "loser_games": (games_lost if won else games_won) if scored else None}


# What the cards showed, for the agent (react.Conversation.shown): live, the user asked about a card's "12 medals in
# 2v2", which were Phazon's 2v2 GOLD figure, and the model, which never sees the cards, invented where it came from
# (docs/web-app-testing-notes.md, finding 9). One clause per player and mode, separated by ";", so each record's numbers
# share a clause, as the number check reads them. The card's own labels are named with what they count.

LISTED = 12  # a sets card's sets written out one by one, up to this many; beyond it only their count


def summary(cards):
    """One line saying what the cards showed, in the words the user saw on them, or "" for no cards."""
    parts = [said for said in (card_summary(c) for c in cards or []) if said]
    if not parts:
        return ""
    return ("Stat cards, at official events; on them MEDALS are GOLD (1st places), SILVER (2nd) and BRONZE (3rd). "
            + " ".join(parts))


def card_summary(card):
    kind = card.get("kind")
    if kind == "leaderboard":
        title = card.get("title") or f"{card.get('event')}, top {card.get('top')}"
        rows = "; ".join(f"{r['rank']}. {' & '.join(r['names'])}"
                         + ("" if card.get("event") or r.get("value") is None else f" {r['value']} {(card.get('unit') or '').lower()}")
                         for r in card["rows"])
        more = f" (the first {len(card['rows'])} of {card['total']})" if card["total"] > len(card["rows"]) else ""
        return f"A leaderboard card, {title.lower() if card.get('title') else title}{more}: {rows}."
    if kind == "lifetime":
        return f"A lifetime card of {player_summary(card['player'])}{recent_summary(card['player'])}."
    if kind == "comparison":
        return "A comparison card of " + "; and of ".join(player_summary(p) for p in card["players"]) + "."
    if kind == "head_to_head":
        a, b = card["players"]
        r = card.get("record") or {}
        record = (f"their 1v1 record, {a['name']} {r.get('wins')}-{r.get('losses')} against {b['name']} in"
                  f" {r.get('sets')} sets, games {r.get('games_won')}-{r.get('games_lost')}"
                  if r.get("sets") else f"no 1v1 sets between {a['name']} and {b['name']}")
        t = (card.get("records") or {}).get("2v2") or {}
        record += (f"; their 2v2 record, {a['name']}'s teams {t['wins']}-{t['losses']} against {b['name']}'s teams in"
                   f" {t['sets']} sets" if t.get("sets") else
                   f"; no 2v2 sets with {a['name']} and {b['name']} on opposite teams")
        return (f"A head-to-head card: {record}; with the lifetime figures of {player_summary(a)}; and of"
                f" {player_summary(b)}.")
    if kind == "teams":
        r, (one, two) = card["record"], card["names"]
        record = (f"their 2v2 record, {one} {r['wins']}-{r['losses']} against {two} in {r['sets']} sets"
                  if r.get("sets") else f"no 2v2 sets between {one} and {two}")
        figures = "; and of ".join(player_summary(p) for team in card["teams"] for p in team)
        return f"A team card: {record}; with the lifetime figures of {figures}."
    if kind == "team":
        a, b = card["players"]
        t = card["together"]
        together = (f"{a['name']} and {b['name']} together in 2v2: {t['events']} events, {t['wins']} wins,"
                    f" {t['medals']} medals, {t['top8s']} top 8s, best placement {t['best']}")
        return f"A partnership card: {together}; with the lifetime figures of {player_summary(a)}; and of {player_summary(b)}."
    if kind == "bracket":
        parts = []
        for b in card["brackets"]:
            played = [(label, s) for labels, sets in ((b["winners_rounds"], b["winners"]), (b["losers_rounds"], b["losers"]),
                                                      (b["grand_rounds"], [[s] for s in b["grand"]]))
                      for label, r in zip(labels, sets) for s in r]
            listed = "; ".join(f"{label.lower()}: {s['sides'][0]['name']} {s['sides'][0]['score']}-{s['sides'][1]['score']}"
                               f" {s['sides'][1]['name']}" for label, s in played)
            parts.append(f"{b['mode']}, the top {b['size']} at {b.get('event') or 'the event'}: {listed}")
        shown = f", opening on {card['initial']}, a switch for {' and '.join(b['mode'] for b in card['brackets'])}" \
            if len(card["brackets"]) > 1 else ""
        return f"A bracket card{shown}. " + ". ".join(parts) + "."
    if kind == "sets":
        sets, total = card.get("sets"), card.get("total")
        where = f" at {card['event']}" if card.get("event") else ""
        if not sets or len(sets) > LISTED:
            return f"A list, {card['title']}{where}, of {total if total is not None else 'its'} sets."
        listed = "; ".join(set_summary(s) for s in sets)
        return f"A list, {card['title']}{where}, oldest first: {listed}."
    return ""


def player_summary(p):
    figures = []
    for mode, said in (("1v1", "in 1v1 only"), ("2v2", "in 2v2 only"), ("1v1 and 2v2", "in both modes together")):
        m = (p.get("modes") or {}).get(mode)  # live, "in 1v1 and 2v2 ... GOLD 12" was read as a 1v1 figure
        if m and m.get("results"):
            figures.append(f"{p['name']} {said} {m['results']} results, GOLD {m['first']}, SILVER {m['second']},"
                           f" BRONZE {m['third']}, TOP 8 {m['top8']}"
                           + (f", TOP 32 {m['top32']}" if m.get("top32") is not None else ""))
    said = "; ".join(figures) or f"{p['name']} with no official results"
    if p.get("first"):
        said += f"; {p['name']}'s first result {p['first']}, latest {p['latest']}"
    earnings = p.get("earnings")
    if earnings is not None:
        said += (f"; {p['name']}'s career earnings ${earnings['amount']:,.0f} ({earnings['source']}, as of"
                 f" {earnings['as_of']})" if earnings.get("amount") is not None
                 else f"; {p['name']}'s career earnings not recorded")
    return said


def recent_summary(p):
    """The lifetime card's recent placements as it opens (both modes), newest first, or ""."""
    shown = ((p.get("recent") or {}).get("1v1 and 2v2")) or []
    if not shown:
        return ""
    return (f"; {p['name']}'s recent placements, newest first: "
            + ", ".join(f"placement {r['placement']} at {r['event']} ({r['date']}, {r['mode']})" for r in shown))


def set_summary(s):
    score = (f" {s['winner_games']}-{s['loser_games']}" if s.get("winner_games") is not None else " (no score recorded)")
    at = f" at {s['event']}" if s.get("event") else ""
    return f"{s['date']}{at}, {s['winner']} beat {s['loser']}{score}"

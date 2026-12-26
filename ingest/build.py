"""The database builder (docs/build-plan.md): a new build in data/db/builds/ from the cache and
curation/ alone.

    python ingest/build.py                build, run the checks, and make the build live if they pass
    python ingest/build.py --no-publish   build and check, but leave the live build as it is
    python ingest/build.py --as-of TIME   build from the responses fetched up to TIME (ISO 8601, UTC
                                          unless it gives a zone); such a build of the past never goes live
    python ingest/build.py --event ID     a dev build of the events named (repeatable), never published
    python ingest/build.py --dev          a dev build of DEV_EVENTS, the awkward cases, never published
    python ingest/build.py status         the live build, the builds kept and the frozen snapshots
    python ingest/build.py rollback       make the build that was live before live again
    python ingest/build.py compare A B    whether two builds hold the same data: each a build ID, 'live', or a file
    python ingest/build.py freeze NAME    copy the live build to data/db/eval/NAME.sqlite, read-only: a frozen
                                          evaluation snapshot, such as eval-v1. A name is never reused

It makes no requests and doesn't read the crawl's planning tables, so it can run while a crawl
does. Without --as-of, the cutoff is the build's start, so a response fetched during the build
isn't used. Each build records what it was made from in its build_info table: the cutoff, the
newest response it saw, the code commit and a hash of every curation file.

The steps fill the tables in the build plan's order (§1), and the checks (checks.py) then decide whether the
build goes live (§3): it passes when no blocking check fails and no "no worse" count got worse than the live
build's. Every build writes a report to data/reports/<build ID>/ (report.py). A full build of the current cache
also rewrites the review list, data/review/review.csv: everything waiting for a person, such as curated rows
skipped, new events, held-out events and merge candidates. Curated rows skipped are listed prominently (!!) at
the end of the log, at the top of the report, and first in the review list.
"""

import argparse
import hashlib
import itertools
import json
import logging
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import build_aliases
import build_events
import build_matches
import build_placements
import build_players
import build_rankings
import build_records
import checks as checking
import curation
import report
from builds import BuildRunning, Builds
from cache import CACHE_DIR, CRAWL_DB, ROOT
from cache_reader import CacheReader, utc_stamp
from checks import Outcome  # noqa: F401 (a build_checks row; tests and callers use build.Outcome)
from curation import AUTO_MERGES, CURATION_DIR
from problems import BuildStop

SCHEMA = Path(__file__).resolve().parent / "schema.sql"
VIEWS = Path(__file__).resolve().parent / "views.sql"
LOG_DIR = ROOT / "data" / "logs"
DEV_EVENTS = [  # awkward cases for a dev build (docs/build-plan.md §6)
    "tournament/brawlhalla-world-championship-expo-2022/event/1v1",  # BCX 2022: big, with many DQs
    "tournament/brawlhalla-world-championship-expo-2022/event/2v2",
    "fcb7a286-3f0c-4f68-f9a5-08ded4cb1c05",  # Autumn Championship NA 2026 1v1, on Challengermode
    "774eaef2-3f11-4c7b-f9ab-08ded4cb1c05",  # its 2v2
    "tournament/europe-steelseries-championship-1/event/brawlhalla-championship-1v1",  # sets fetched pool by pool
    "tournament/north-america-crew-battle-invitational/event/brawlhalla-crew-battle-3v3",  # a crew battle on start.gg
    "d883b17c-e3b4-428b-6372-08debb341c9c",  # a crew battle on Challengermode (NA 2026)
    "series/pro-series-2019-na", "series/pro-series-2019-eu", "series/pro-series-2021-na",  # Stats API only
    "tournament/ceo-dreamland/event/brawlhalla-doubles",  # 2v2, filed as 1v1
    "tournament/brawl-league-masters-season-4-na-1/event/swiss",  # one competition in two phases
    "tournament/brawl-league-masters-season-4-na-1/event/top-8-finals",
    "tournament/sea-league-week-1-4/event/brawlhalla-singles",  # standings miss entrants who played
    "tournament/max-mode-2025/event/brawlhalla-1v1",
    "tournament/ceo-dreamland-2020/event/brawlhalla-1v1",
]

class Build:
    """What a step works with: the new database, the cache, the curation files, the events chosen for a
    dev build (None: all), the log, and build_info to add to."""

    def __init__(self, db, reader, curation_dir, log, events=None, auto_merges=AUTO_MERGES):
        self.db, self.reader, self.curation_dir, self.log = db, reader, Path(curation_dir), log
        self.events = set(events) if events is not None else None
        self.auto_merges = auto_merges
        self.curation = None  # set by the curation step
        self.players = None  # the player registry, set by the players step
        self.skipped = []  # curation.Skipped: curated rows skipped, by file and line, with the reason
        self.entrant_sizes = self.size_problems = None  # set by the hold-outs step
        self.live, self.live_reason = None, "not compared"  # the live build's file, to compare with, or why not
        self.unused_exceptions = []  # check_exceptions.csv rows that explain no failure, set by the checks
        self.info = {}


def load_curation(build):
    """Step 1: every curated file, checked before the cache is read (curation.py)."""
    build.curation = cur = curation.load(build.curation_dir, build.auto_merges)
    auto = sum(1 for m in cur.merges if m.source == "auto")
    build.log(f"  {len(cur.events)} event rows, {len(cur.format_rules)} format rules, {len(cur.event_aliases)} event"
              f" aliases, {len(cur.event_terms)} event terms, {len(cur.player_aliases)} player aliases,"
              f" {len(cur.merges)} merges ({auto} automatic), {len(cur.rejections)} rejections")
    for merge, reason in cur.dropped_auto:
        build.log(f"  automatic merge of {merge.player_id} into {merge.canonical_player_id} dropped: {reason}")


STEPS = [  # (name, function(build)) in the build plan's order; each fills its tables
    ("curation", load_curation),
    ("events", build_events.step),
    ("players", build_players.players_step),
    ("standings", build_players.standings_step),
    ("placements", build_placements.step),
    ("matches", build_matches.step),
    ("hold-outs", build_events.hold_out_step),
    ("aliases", build_aliases.aliases_step),
    ("merges", build_aliases.merges_step),
    ("set records", build_records.step),
    ("rankings", build_rankings.step),
]
CHECKS = checking.CHECKS  # functions(build) returning Outcomes


def stamp(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def schema_parts():
    """schema.sql split in two: the tables, made first, and the secondary indexes (CREATE INDEX), made once
    the steps have loaded the rows. No step relies on those indexes while it loads."""
    text = SCHEMA.read_text(encoding="utf-8")
    indexes = re.findall(r"^CREATE INDEX [^;]+;", text, re.M)
    return re.sub(r"^CREATE INDEX [^;]+;", "", text, flags=re.M), "\n".join(indexes)


def code_version():
    """The commit the code was built from, and whether ingest/ had uncommitted changes then."""
    def git(*args):
        try:
            return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=30).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None
    commit = git("rev-parse", "HEAD")
    if not commit:
        return {"code_commit": "unknown", "code_changed": "unknown"}
    return {"code_commit": commit, "code_changed": "yes" if git("status", "--porcelain", "--", "ingest") else "no"}


def curation_hashes(curation_dir, auto_merges=None):
    """A short SHA-256 of every curation file, and of data/review/auto_merges.csv if there is one, so two
    builds' inputs can be compared."""
    hashes = {f.name: hashlib.sha256(f.read_bytes()).hexdigest()[:16] for f in sorted(Path(curation_dir).glob("*.csv"))}
    if auto_merges and Path(auto_merges).exists():
        hashes["data/review/auto_merges.csv"] = hashlib.sha256(Path(auto_merges).read_bytes()).hexdigest()[:16]
    return hashes


def make_build(builds=None, as_of=None, publish=True, log=print, cache_dir=CACHE_DIR, crawl_db=CRAWL_DB,
               curation_dir=CURATION_DIR, auto_merges=AUTO_MERGES, events=None, steps=None, checks=None):
    """Make a build, and publish it if its checks pass and `publish` is set. Returns (build ID, passed).
    With `events`, a dev build of just those, which is never published.

    The report goes to data/reports/<build ID>/, next to data/db/, and so does the review list of a dev build or
    a build of the past; a full build of the current cache rewrites data/review/review.csv. A step that raises
    leaves its partial file behind, and the next build's pruning removes it."""
    builds = builds or Builds()
    steps = STEPS if steps is None else steps
    data = builds.db_dir.parent  # data/, where the reports and the review list are
    with builds.lock(log=log):
        started = datetime.now(timezone.utc)
        build_id = builds.new_id(started)
        reader = CacheReader(cache_dir, crawl_db, as_of=as_of or started.isoformat())
        db = sqlite3.connect(builds.start(build_id))
        try:
            db.execute("PRAGMA journal_mode = OFF")  # an unfinished build is thrown away, so no rollback journal
            db.execute("PRAGMA synchronous = OFF")
            db.execute("PRAGMA cache_size = -262144")  # 256 MB, rather than 2 MB: the big tables fit
            db.execute("PRAGMA temp_store = MEMORY")  # sorts for windows and GROUP BYs stay off the disk
            tables, indexes = schema_parts()
            db.executescript(tables)
            db.executescript(VIEWS.read_text(encoding="utf-8"))  # now, so a step can classify events with v_events
            build = Build(db, reader, curation_dir, log, events, auto_merges)
            compare_with(build, builds, as_of)
            build.info.update(build_id=build_id, started_at=stamp(started), as_of=reader.as_of,
                              cache_cutoff=reader.cutoff(), **code_version(),
                              curation=json.dumps(curation_hashes(curation_dir, auto_merges)),
                              scope="all events" if events is None else json.dumps(sorted(events)))
            log(f"Build {build_id}: responses fetched up to {reader.as_of}; the newest is from {build.info['cache_cutoff']}")
            for name, step in steps:
                begun = time.monotonic()
                step(build)
                db.commit()
                log(f"  {name}: {time.monotonic() - begun:.1f} s")
            begun = time.monotonic()
            db.executescript(indexes)  # once the rows are in: faster than keeping them up to date row by row
            db.execute("ANALYZE")  # statistics for the query planner: without them a view can take minutes
            db.commit()
            log(f"  indexes and statistics: {time.monotonic() - begun:.1f} s")
            log(f"  views: {compile_views(db)} created, and each compiles")
            begun = time.monotonic()
            outcomes = checking.run(build, checks, log)
            db.executemany("INSERT INTO build_checks (check_id, gate, subject, outcome, detail) VALUES (?, ?, ?, ?, ?)",
                           outcomes)
            passed = checking.passed(outcomes)
            log(f"  checks: {time.monotonic() - begun:.1f} s")
            items = report.review_items(build, outcomes, data / "review" / "merge_candidates.csv")
            names = checking.events_named(db)  # for the report
            build.info.update(finished_at=stamp(datetime.now(timezone.utc)), verdict="pass" if passed else "fail")
            build.info["curated_rows_skipped"] = json.dumps([str(s) for s in build.skipped])
            db.executemany("INSERT INTO build_info (key, value) VALUES (?, ?)", sorted(build.info.items()))
            db.commit()
            db.execute("PRAGMA journal_mode = DELETE")  # readers get one self-contained file
        finally:
            db.close()
            reader.close()
        for o in outcomes:
            if o.subject == "":
                log(f"  {'FAILED ' if o.outcome == 'fail' else ''}{o.check_id} ({o.gate}): {o.detail}")
        builds.finish(build_id, passed)
        if not passed:
            note = f"It's kept as builds/{builds.path(build_id, 'failed').name}, and the live build stays."
        elif publish and events is None:
            builds.publish(build_id)
            note = "It's live."
        else:
            note = f"It's not published: {'a dev build' if events is not None else 'as asked'}."
        log(f"Build {build_id} {'passed' if passed else 'failed its checks'}. {note}")
        builds.prune(log)
        current = events is None and as_of is None  # a full build of the current cache
        review = data / "review" / "review.csv" if current else data / "reports" / build_id / "review.csv"
        report.write_review(review, items)
        path = report.write_report(data / "reports" / build_id, build_id, build.info, outcomes, items,
                                   shown(review, data), note, build.skipped, names)
        report.prune(data / "reports", {b for b, _ in builds.files()})
        log(f"Report: {shown(path, data)}; review list: {shown(review, data)} ({len(items)} items)")
        report_skipped([str(s) for s in build.skipped], log)  # last, so it can't be missed
    return build_id, passed


def shown(path, data):
    """A path as the log and report show it: from the project root, e.g. data/review/review.csv."""
    return path.relative_to(data.parent).as_posix()


def compare_with(build, builds, as_of):
    """Point the build at the live build it's compared with, or say why there's none."""
    live = builds.live_path()
    if as_of:
        build.live_reason = "a build of the past (--as-of) isn't compared with the live build"
    elif live is None or not live.exists():
        build.live_reason = "there's no live build"
    else:
        build.live = live
    build.info["compared_with"] = (f"nothing: {build.live_reason}" if build.live is None else
                                   f"the live build {live.stem}" + ("" if build.events is None else
                                                                     ", on this dev build's events only"))


def compile_views(db):
    """Compile every view, so a view that doesn't work stops the build. Returns how many there are."""
    names = [name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'view' ORDER BY name")]
    for name in names:
        db.execute(f"EXPLAIN SELECT * FROM {name}").fetchall()
    return len(names)


def report_skipped(skipped, log):
    """Curated rows skipped because the cache has no record of the player they name: listed at the end of
    every build, and in `status`, so a typo gets caught (decided 2026-10-06)."""
    if skipped:
        log(f"!! {len(skipped)} curated row(s) skipped. Check each for a typo:")
        for row in skipped:
            log(f"!!   {row}")


SKIPPED_TABLES = ("build_info", "build_checks")  # what a build was made from, when, and how its checks went
# (including which live build it was compared with), so they differ between any two builds by design


def build_file(builds, name):
    """A build's file from 'live', a build ID (in any state) or a path."""
    if name == "live":
        if builds.live_path() is None:
            raise ValueError("no build is live")
        return builds.live_path()
    for build_id, state in builds.files():
        if build_id == name:
            return builds.path(build_id, state)
    if Path(name).is_file():
        return Path(name)
    raise ValueError(f"no build {name!r}: give a build ID, 'live' or a file")


def compare(a, b, log=print):
    """Whether two build files hold the same data: the same schema (tables, views and indexes) and the same rows
    in every table but build_info and build_checks (SKIPPED_TABLES), compared in sorted order, so the order rows
    were written in doesn't matter. Two builds from the same cache, curation and code must be identical (Phase 1's
    done criteria, docs/build-plan.md §3). Returns True if they are."""
    dbs = [sqlite3.connect(Path(p).resolve().as_uri() + "?mode=ro", uri=True) for p in (a, b)]
    try:
        schema = "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
        schemas = [{(kind, name): sql for kind, name, sql in db.execute(schema)} for db in dbs]
        changed = sorted(k for k in schemas[0].keys() | schemas[1].keys() if schemas[0].get(k) != schemas[1].get(k))
        if changed:
            log(f"  schemas differ: {', '.join(f'{kind} {name}' for kind, name in changed)}")
        same = not changed
        tables = sorted({name for kind, name in schemas[0].keys() & schemas[1].keys() if kind == "table"}
                        - set(SKIPPED_TABLES))
        for table in tables:
            width = len(dbs[0].execute(f"SELECT * FROM {table} LIMIT 0").description)
            order = f"SELECT * FROM {table} ORDER BY {', '.join(str(i) for i in range(1, width + 1))}"
            digests = []
            for db in dbs:
                digest, n = hashlib.sha256(), 0
                for row in db.execute(order):
                    digest.update(repr(row).encode("utf-8"))
                    n += 1
                digests.append((n, digest.hexdigest()))
            if digests[0] == digests[1]:
                log(f"  {table}: {digests[0][0]} rows, identical")
                continue
            same = False
            first = next(((x, y) for x, y in itertools.zip_longest(dbs[0].execute(order), dbs[1].execute(order))
                          if x != y), None)
            log(f"  {table}: {digests[0][0]} rows against {digests[1][0]}, and they differ; first: {first[0]!r}"
                f" against {first[1]!r}")
        return same
    finally:
        for db in dbs:
            db.close()


def read_info(path):
    """A build file's build_info, or {} if it can't be read."""
    try:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            return dict(db.execute("SELECT key, value FROM build_info"))
        finally:
            db.close()
    except sqlite3.Error:
        return {}


def show_status(builds):
    live = builds.live()
    if live:
        before = [b for b in live["history"][:-1] if builds.path(b).exists()]
        print(f"Live build: {live['build']} ({live['how']} {live['at']}). Earlier live builds kept for a rollback:"
              f" {', '.join(reversed(before)) or 'none'}")
        report_path = builds.db_dir.parent / "reports" / live["build"] / "report.md"
        if report_path.exists():
            print(f"Its report: {shown(report_path, builds.db_dir.parent)}")
        report_skipped(json.loads(read_info(builds.live_path()).get("curated_rows_skipped") or "[]"), print)
    else:
        print("No build is live yet.")
    files = builds.files()
    if not files:
        return
    print(f"\n{'Build':<20}{'State':<9}{'Size':>9}  {'Responses up to':<34}Newest response")
    for build_id, state in files:
        path = builds.path(build_id, state)
        info = read_info(path) if state != "partial" else {}
        mark = "  (live)" if live and build_id == live["build"] else ""
        print(f"{build_id:<20}{state:<9}{path.stat().st_size / 1e6:>7.1f}MB  {info.get('as_of') or '-':<34}"
              f"{info.get('cache_cutoff') or '-'}{mark}")
    frozen = builds.frozen()
    if frozen:
        print("\nFrozen evaluation snapshots (data/db/eval/):")
        for name, path in frozen:
            info = read_info(path)
            print(f"  {name}: build {info.get('build_id', '?')}, frozen {info.get('frozen_at', '?')}")


def make_logger():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("build")
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S")
    for handler in (logging.StreamHandler(sys.stdout), logging.FileHandler(LOG_DIR / "build.log", encoding="utf-8")):
        handler.setFormatter(fmt)
        logger.addHandler(handler)
    return logger.info


def main():
    sys.stdout.reconfigure(errors="replace")  # player names can't always be printed in the console's code page
    parser = argparse.ArgumentParser(description="Build the database from the cache and curation/, or manage builds.")
    parser.add_argument("command", nargs="?", default="build", choices=["build", "status", "rollback", "compare", "freeze"])
    parser.add_argument("names", nargs="*", metavar="NAME",
                        help="compare: two builds (build IDs, 'live' or files); freeze: the snapshot's name, e.g. eval-v1")
    parser.add_argument("--as-of", metavar="TIME",
                        help="build from the responses fetched up to TIME (ISO 8601; UTC unless it gives a zone);"
                             " such a build never goes live")
    parser.add_argument("--no-publish", action="store_true", help="build and check, but leave the live build as it is")
    parser.add_argument("--event", action="append", metavar="ID",
                        help="a dev build of just this event (repeat for more); never published")
    parser.add_argument("--dev", action="store_true", help="a dev build of the awkward cases in DEV_EVENTS; never published")
    args = parser.parse_args()
    if args.command != "build" and (args.as_of or args.no_publish or args.event or args.dev):
        parser.error("--as-of, --no-publish, --event and --dev go with build")
    wanted = {"compare": 2, "freeze": 1}.get(args.command, 0)
    if len(args.names) != wanted:
        parser.error(f"{args.command} takes {wanted or 'no'} name{'s' if wanted != 1 else ''}")
    if args.as_of:
        try:
            utc_stamp(args.as_of)
        except ValueError:
            parser.error(f"--as-of: not an ISO 8601 time: {args.as_of}")
    builds = Builds()
    if args.command == "status":
        show_status(builds)
        return
    if args.command == "rollback":
        try:
            was = builds.live()["build"] if builds.live() else None
            print(f"Live build: {builds.rollback()} (rolled back from {was})")
        except ValueError as e:
            sys.exit(str(e))
        return
    if args.command == "compare":
        try:
            a, b = (build_file(builds, name) for name in args.names)
        except ValueError as e:
            sys.exit(str(e))
        print(f"Comparing {a.name} with {b.name}, every table but {' and '.join(SKIPPED_TABLES)}:")
        same = compare(a, b)
        print("They hold the same data." if same else "They differ.")
        sys.exit(0 if same else 1)
    if args.command == "freeze":
        try:
            path = builds.freeze(args.names[0])
        except ValueError as e:
            sys.exit(str(e))
        print(f"Froze the live build {read_info(path).get('build_id')} as {args.names[0]}: {path}")
        return
    log = make_logger()
    events = (args.event or []) + (DEV_EVENTS if args.dev else []) or None
    try:
        _, passed = make_build(builds, as_of=args.as_of, publish=not (args.no_publish or args.as_of), log=log,
                               events=events)
    except BuildRunning as e:
        log(str(e))
        sys.exit(2)
    except BuildStop as e:  # a curation error, or data the build can't work around
        log("The build stopped, and the live build stays. Fix these first:")
        for problem in e.problems:
            log(f"  {problem}")
        sys.exit(1)
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()

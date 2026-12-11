"""Review the recurrence calls that actually change a published figure.

The window fields sit outside the end-time eval harness (see
notes/end-time-eval.md), so this stands in for a sample instead: it enumerates
every call that flips an answer, rather than drawing one.

  downgraded — the recurrence rule turned an outage into a restriction, so a
               wrong "daily" here erases a real outage from the index entirely
  charged    — the notice's own text describes a repeating window but no window
               was extracted, so a nightly regime is being charged as one
               continuous outage (see notes/data-quality.md, "Recurring
               windows were charged as continuous outages")

Sorted by the hours at stake so a partial pass still covers most of the
exposure. Re-run after any prompt change or corpus run.
"""

import argparse
import csv
import re
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from uisce.config import DB_PATH, RECURRING
from uisce.site import (
    COLLECTION_START,
    case_ref,
    classify,
    collect_lifts,
    describes_recurrence,
    event_windows,
    merge,
    recurring_events,
    resolve_case,
    select_cases,
)

REVIEW_DIR = Path("data/eval")
REVIEW_GLOB = "recurrence_review*.csv"

FIELDNAMES = [
    "case_id",
    "reference_num",
    "county",
    "title",
    "pins",
    "effect",
    "hours",
    "text_says_recurring",
    "model_says_recurring",
    "model_window",
    "human_verdict",
    "human_window",
    "human_notes",
    "description",
]


def plain(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html or "").split())


def consequential(db_path=DB_PATH, now=None):
    """Every event whose recurrence call changes a published figure, worst first."""
    now = now or datetime.now(timezone.utc)
    with sqlite3.connect(db_path) as conn:
        rows = select_cases(conn)
        descriptions = dict(conn.execute("SELECT id, description FROM cases"))

    lifts = collect_lifts(rows)
    shared = event_windows(rows)
    recurring = recurring_events(rows, shared)

    events = defaultdict(lambda: {"iv": [], "ids": [], "window": None})
    for row in rows:
        key = (row["county"], case_ref(row))
        case = resolve_case(row, lifts, now, shared.get(key), key in recurring)
        if case is None:
            continue
        event = events[key]
        event["iv"].extend(case.intervals)
        event["ids"].append(row["id"])
        event["sev"] = case.sev
        # what the class would be if recurrence were never consulted
        event["plain_sev"] = classify(row, recurring=False)
        event["title"] = row["title"]
        # across every pin, not just the last: a multi-pin event states the
        # window in the notice that announced it and not in the one that
        # reported completion, and either is enough to want a human to look
        text = plain(descriptions.get(row["id"]))
        event["says_recurring"] = event.get("says_recurring") or describes_recurrence(text)
        if len(text) > len(event.get("text") or ""):
            event["text"] = text
        if row["end_recurrence"] == RECURRING:
            event["window"] = (
                row["end_window_open"],
                row["end_window_close"],
                row["end_window_first_date"],
            )
        elif shared.get(key) and event["window"] is None:
            event["window"] = shared[key]

    out = []
    for (county, ref), event in events.items():
        downgraded = event["plain_sev"] == "outage" and event["sev"] == "degraded"
        missed = event["sev"] == "outage" and event["says_recurring"]
        if not (downgraded or missed):
            continue
        # covered hours the site has seen: the call's weight on the bars and counts
        hours = (
            sum(
                max(0.0, (min(end, now) - max(start, COLLECTION_START)).total_seconds())
                for start, end in merge(event["iv"])
            )
            / 3600
        )
        out.append(
            {
                "case_id": min(event["ids"]),
                "reference_num": ref,
                "county": county,
                "title": event["title"],
                "pins": len(event["ids"]),
                "effect": "downgraded to restriction" if downgraded else "charged as outage",
                "hours": round(hours),
                "text_says_recurring": "yes" if event["says_recurring"] else "no",
                "model_says_recurring": "yes" if event["window"] else "no",
                "model_window": (
                    f"{event['window'][0]}-{event['window'][1]} from {event['window'][2]}"
                    if event["window"]
                    else ""
                ),
                "human_verdict": "",
                "human_window": "",
                "human_notes": "",
                "description": event["text"],
            }
        )
    out.sort(key=lambda row: -row["hours"])
    return out


def unique_review_path(day, directory=REVIEW_DIR):
    """A path that does not exist yet, suffixing _r2, _r3 on repeat runs.

    A review file is hand-labelled, so overwriting one silently destroys work
    that cannot be regenerated. Re-running on the same day is the normal case —
    you fix a rule and want to see what moved — so it has to be safe.
    """
    path = directory / f"recurrence_review_{day}.csv"
    attempt = 1
    while path.exists():
        attempt += 1
        path = directory / f"recurrence_review_{day}_r{attempt}.csv"
    return path


def review(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    records = consequential()
    day = datetime.now(timezone.utc).date().isoformat()
    path = args.out or unique_review_path(day)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(records)

    at_stake = sum(r["hours"] for r in records)
    disagree = [r for r in records if r["text_says_recurring"] != r["model_says_recurring"]]
    print(f"Wrote {path}: {len(records)} event(s), {at_stake:,} hours at stake")
    for effect in ("downgraded to restriction", "charged as outage"):
        sel = [r for r in records if r["effect"] == effect]
        if sel:
            print(f"  {len(sel):>3} {effect:<26} {sum(r['hours'] for r in sel):>10,} hours")
    print(f"  {len(disagree)} row(s) where the text and the model disagree — read those first")


def score(argv=None):
    """Report the verdicts on a reviewed file."""
    parser = argparse.ArgumentParser(description=score.__doc__)
    parser.add_argument("--csv", type=Path, default=None)
    args = parser.parse_args(argv)
    path = args.csv or max(REVIEW_DIR.glob(REVIEW_GLOB), key=lambda p: p.stat().st_mtime)

    rows = list(csv.DictReader(open(path)))
    # reviews written before 2026-10-06 are weighted in person-hours
    old = rows and "person_h" in rows[0]
    col, unit = ("person_h", "person-hours") if old else ("hours", "hours")
    done = [row for row in rows if row["human_verdict"].strip()]
    print(f"{path}: {len(done)} of {len(rows)} row(s) reviewed")
    if not done:
        print("  Nothing labelled yet. Fill human_verdict with 'correct' or 'wrong'.")
        return

    for verdict in ("correct", "wrong"):
        sel = [row for row in done if row["human_verdict"].strip().lower() == verdict]
        if sel:
            weight = sum(int(row[col]) for row in sel)
            print(f"  {verdict:<8} {len(sel):>3} event(s), {weight:>10,} {unit}")
    wrong = [row for row in done if row["human_verdict"].strip().lower() == "wrong"]
    if wrong:
        print("\n  Calls to fix:")
        for row in wrong:
            print(
                f"    {row['reference_num'] or row['case_id']} ({row['county']}) "
                f"— {row['effect']}, "
                f"{int(row[col]):,} {unit}"
            )
            if row["human_notes"]:
                print(f"      {row['human_notes']}")
    unreviewed = len(rows) - len(done)
    if unreviewed:
        remaining = sum(int(row[col]) for row in rows if not row["human_verdict"].strip())
        print(f"\n  {unreviewed} row(s) left, {remaining:,} {unit} unreviewed")

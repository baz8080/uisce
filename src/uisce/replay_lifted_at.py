"""Rebuild data/lifted_at.csv by replaying published DB snapshots.

For the lifts made before cases.lifted_at existed, and for any made between a
replay and the first build that carries the column. See notes/boil-notices.md
("The feed retitles the notice as its own lift").

    uv run uisce-replay-lifted-at --snapshots <dir>

The snapshots are downloaded as replay_closed_at.py says.
"""

import argparse
import csv
import sqlite3
from pathlib import Path

from uisce.config import LIFT_CATEGORIES, LIFT_OF, LIFTED_AT_PATH
from uisce.pipeline import classify_category
from uisce.replay_closed_at import snapshot_files


def standing_notices(tag, path):
    """(when the snapshot last read the feed, {case id: category}), boil and
    do-not-consume notices and their lifts only."""
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
        columns = {column[1] for column in conn.execute("PRAGMA table_info(cases)")}
        if "last_seen" in columns:
            (read_at,) = conn.execute("SELECT MAX(last_seen) FROM cases").fetchone()
        else:
            # the releases up to 2026-07-17 predate the column; the day's end is
            # never before an issue of that day
            read_at = f"{tag[:10]}T23:59:59+00:00"
        titles = conn.execute("SELECT id, title FROM cases WHERE title IS NOT NULL").fetchall()
    categories = {case_id: rule.slug for case_id, title in titles if (rule := classify_category(title))}
    standing = LIFT_CATEGORIES | LIFT_OF.keys()
    return read_at, {case_id: slug for case_id, slug in categories.items() if slug in standing}


def replay(snapshots):
    """{case id: when a snapshot first showed it as a lift}, for the cases an
    earlier snapshot showed as issued. One issued again loses its stamp."""
    issued, lifted_at = set(), {}
    for tag, path in snapshots:
        read_at, notices = standing_notices(tag, path)
        for case_id, category in notices.items():
            if category in LIFT_OF:
                issued.add(case_id)
                lifted_at.pop(case_id, None)
            elif case_id in issued:
                lifted_at.setdefault(case_id, read_at)
    return lifted_at


def run(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots", required=True, help="Directory of uisce.db snapshots, named <release-tag>.db")
    parser.add_argument("--out", default=LIFTED_AT_PATH, type=Path)
    args = parser.parse_args(argv)

    lifted_at = replay(snapshot_files(args.snapshots))
    with open(args.out, "w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["id", "lifted_at"])
        writer.writerows(sorted(lifted_at.items()))
    print(f"Wrote {len(lifted_at)} lifts to {args.out}")

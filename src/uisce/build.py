import json
import re
import sqlite3
from datetime import UTC, date, datetime, time

from uisce.config import (
    DB_PATH,
    DUBLIN,
    EARLIEST_START_YEAR,
    JSONL_PATH,
    LIFT_CATEGORIES,
    RECURRING,
    plausible_start,
)
from uisce.inference import cases_needing_inference, current_states, readable_latest

NO_END_SIGNAL_SOURCES = {"not_found", "lifted_immediate"}


def create_table(conn):
    conn.execute("DROP TABLE IF EXISTS inferred_cases")
    conn.execute("""
        CREATE TABLE inferred_cases (
            case_id INTEGER PRIMARY KEY REFERENCES cases(id),
            end_description_hash TEXT NOT NULL,
            end_input_start_date TEXT,
            end_model TEXT NOT NULL,
            end_prompt_version INTEGER NOT NULL,
            end_notes TEXT,
            end_source TEXT NOT NULL,
            end_local_date TEXT,
            end_local_time TEXT,
            end_inferred_at TEXT NOT NULL,
            notice_to_end_seconds REAL,
            -- prompt v3: a notice describing a window that repeats over a date
            -- range ("daily from 10pm until 7am, from 9 July to 27 July") is not
            -- one continuous outage. NULL on every v2 record, which reads as
            -- "not recurring" and leaves the case behaving exactly as before.
            end_recurrence TEXT,
            end_window_open TEXT,
            end_window_close TEXT,
            end_window_first_date TEXT
        )
    """)


def reported_end_utc(local_date, local_time):
    """The instant a notice says it ends, as UTC, or None if it names no date.

    The values are wall clock in Irish time, so the date and time are combined
    with Europe/Dublin and converted rather than offset. A date with no time
    means the end of that day: a notice saying "until Friday" has not ended on
    Friday morning.

    site.py imports this to anchor the negative-span family — cases whose
    reported end precedes their publication timestamp, so the span below is
    NULL but the *end* is known. See notes/data-quality.md.
    """
    if not local_date:
        return None

    year, month, day = (int(p) for p in local_date.split("-"))
    # an extractor handed a typo'd start can resolve a year-less date against it
    if year < EARLIEST_START_YEAR:
        return None
    if local_time:
        hour, minute = (int(p) for p in local_time.split(":"))
        second = 0
    else:
        hour, minute, second = 23, 59, 59

    return datetime(year, month, day, hour, minute, second, tzinfo=DUBLIN).astimezone(UTC)


def compute_notice_to_end_seconds(start_date, end_source, local_date, local_time):
    """Seconds from notice publication (cases.start_date) to the end the notice
    reports. This is NOT outage duration: the start is when Uisce Éireann
    published the notice, not when supply was lost, and for the scheduled_*
    sources the end is a stated plan rather than an observed completion.
    See notes/data-quality.md."""
    if end_source in NO_END_SIGNAL_SOURCES or not local_date or not start_date:
        return None
    if not plausible_start(start_date):
        return None

    end_utc = reported_end_utc(local_date, local_time)
    if end_utc is None:
        return None
    start_utc = datetime.fromisoformat(start_date)

    elapsed = (end_utc - start_utc).total_seconds()
    return elapsed if elapsed >= 0 else None


MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def time_forms(value):
    """Ways a notice might write a time of day, given "HH:MM".

    "22:00" -> {"22:00", "10pm", "10 pm", "10.00pm", ...}. Deliberately generous:
    a spelling this misses reads as a value the text does not contain, so the
    cost of a gap here is a false alarm, not a missed one.
    """
    clock = time.fromisoformat(value)
    hour12 = clock.hour % 12 or 12
    meridiem = "am" if clock.hour < 12 else "pm"
    forms = {f"{clock.hour:02d}:{clock.minute:02d}", f"{clock.hour}:{clock.minute:02d}"}
    if clock.minute:
        stem = [f"{hour12}:{clock.minute:02d}", f"{hour12}.{clock.minute:02d}"]
    else:
        stem = [f"{hour12}", f"{hour12}:00", f"{hour12}.00"]
    forms |= {f"{s}{sep}{meridiem}" for s in stem for sep in ("", " ")}
    return forms


def date_forms(value):
    """Ways a notice might write a date, given "YYYY-MM-DD"."""
    day = date.fromisoformat(value)
    month = MONTHS[day.month - 1]
    suffix = "th" if 4 <= day.day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day.day % 10, "th")
    return {
        f"{day.day} {month}",
        f"{day.day:02d} {month}",
        f"{day.day} {month[:3]}",
        f"{day.day}{suffix} {month}",
        f"{day.day}{suffix} of {month}",
        f"{day.day}/{day.month:02d}",
        f"{day.day:02d}/{day.month:02d}",
        f"{day.day}/{day.month}",
        f"{day.day}-{day.month:02d}",
        f"{day.day:02d}-{day.month:02d}",
    }


def _lowered_text(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html or "").split()).lower()


def _quoted(forms, text):
    return any(f.lower() in text for f in forms)


def unquotable_windows(conn):
    """(flagged, inert) recurring windows whose values are not in the notice text.

    Needs no labelled data: every window value should be quotable from the
    description the model read, so a reported "22:00" appearing nowhere in the
    text was invented. See notes/end-time-eval.md ("unquotable_windows in
    build.py") for why this is the only standing check on these fields, and
    why an absent first date counts as `inert` rather than flagged.
    """
    rows = conn.execute(
        """
        SELECT c.id, c.description, c.start_date,
               i.end_window_open, i.end_window_close, i.end_window_first_date
        FROM cases c JOIN inferred_cases i ON i.case_id = c.id
        WHERE i.end_recurrence = ? AND i.end_window_open IS NOT NULL
        """,
        (RECURRING,),
    ).fetchall()

    flagged, inert = [], 0
    for case_id, description, start_date, open_t, close_t, first_date in rows:
        text = _lowered_text(description)
        missing = [
            f"{label} {value}"
            for label, value in (("open", open_t), ("close", close_t))
            if not _quoted(time_forms(value), text)
        ]
        if first_date and not _quoted(date_forms(first_date), text):
            if first_date <= (start_date or "")[:10]:
                inert += 1
            else:
                missing.append(f"first date {first_date}")
        if missing:
            flagged.append((case_id, missing))
    return flagged, inert


UNQUOTABLE_SHOWN = 15
STALE_SHOWN = 50


def first_start_date_per_case(records):
    earliest = {}
    for record in records:
        current = earliest.get(record["case_id"])
        if current is None or record["inferred_at"] < current["inferred_at"]:
            earliest[record["case_id"]] = record
    return {case_id: record["start_date"] for case_id, record in earliest.items()}


def implausible_starts(conn):
    return [
        case_id
        for (case_id,) in conn.execute(
            "SELECT id FROM cases WHERE start_date < ? ORDER BY id", (str(EARLIEST_START_YEAR),)
        )
    ]


def count_never_inferred(conn):
    """Cases uisce-infer selects that have no inferred_cases row: the rules
    abstained and the model has not run since. Almost all are open (they are the
    newest cases), and open cases with no end signal accrue to "now" on the site,
    so the backlog lands exactly where it distorts most. See
    notes/pipeline-dependencies.md."""
    lifts = sorted(LIFT_CATEGORIES)
    return conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(status = 'Open'), 0) FROM cases "
        "WHERE description IS NOT NULL "
        f"AND COALESCE(work_category, '') NOT IN ({', '.join('?' * len(lifts))}) "
        "AND id NOT IN (SELECT case_id FROM inferred_cases)",
        lifts,
    ).fetchone()


def stale_cases(conn, latest, unreadable):
    """Case ids whose published record `uisce-infer` would redo: its description
    has changed since, or its extractor or prompt is retired. Asked of inference's
    own selection and states, so the warning and the redo cannot disagree; a case
    whose newest record is unreadable has its own warning. The record is still
    the best answer there is until a run replaces it."""
    redo_unreadable = {r["case_id"] for r in unreadable}
    return sorted(
        row["id"]
        for row in cases_needing_inference(conn, current_states(latest, unreadable))
        if row["id"] in latest and row["id"] not in redo_unreadable
    )


def check_cases_cover(conn, case_ids):
    known_ids = {row[0] for row in conn.execute("SELECT id FROM cases")}
    missing = sorted(case_ids - known_ids)
    if missing:
        raise RuntimeError(
            f"{len(missing)} case_id(s) in {JSONL_PATH} are not present in {DB_PATH} "
            f"(range {missing[0]}-{missing[-1]}). The local DB is likely older than "
            "whatever DB the inference run used. Refresh it first, e.g.:\n"
            "  scripts/fetch-db.sh"
        )


def run():
    with open(JSONL_PATH) as jsonl:
        records = [json.loads(line) for line in jsonl if line.strip()]

    first_start_dates = first_start_date_per_case(records)
    latest_by_case, unreadable = readable_latest(records)
    latest = list(latest_by_case.values())

    rows = [
        (
            r["case_id"],
            r["description_hash"],
            first_start_dates[r["case_id"]],
            r["model"],
            r["prompt_version"],
            r["notes"],
            r["end_source"],
            r["local_date"],
            r["local_time"],
            r["inferred_at"],
            compute_notice_to_end_seconds(
                first_start_dates[r["case_id"]], r["end_source"], r["local_date"], r["local_time"]
            ),
            # .get(), not [], because a resumable v3 corpus run leaves this file
            # holding a mix of v2 and v3 records for a long time and readable_latest
            # returns either. A v2 record must project as NULLs, not a KeyError —
            # that is what keeps the site correct mid-migration.
            r.get("recurrence"),
            r.get("window_open"),
            r.get("window_close"),
            r.get("window_first_date"),
        )
        for r in latest
    ]

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        check_cases_cover(conn, {r["case_id"] for r in latest})
        # DROP and CREATE autocommit outside an explicit transaction, so a
        # failure after them would leave the site an empty table.
        conn.execute("BEGIN")
        create_table(conn)
        conn.executemany(
            """
            INSERT OR REPLACE INTO inferred_cases (
                case_id, end_description_hash, end_input_start_date, end_model,
                end_prompt_version, end_notes, end_source, end_local_date,
                end_local_time, end_inferred_at, notice_to_end_seconds,
                end_recurrence, end_window_open, end_window_close, end_window_first_date
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        never_inferred, never_inferred_open = count_never_inferred(conn)
        unquotable, inferred_first_dates = unquotable_windows(conn)
        stale = stale_cases(conn, latest_by_case, unreadable)
        implausible = implausible_starts(conn)

    print(f"Upserted {len(rows)} rows into inferred_cases")
    if unreadable:
        shown = ", ".join(str(r["case_id"]) for r in unreadable[:STALE_SHOWN])
        more = f" and {len(unreadable) - STALE_SHOWN} more" if len(unreadable) > STALE_SHOWN else ""
        print(
            f"::warning::{len(unreadable)} case(s) have a newest record in {JSONL_PATH} "
            "that build cannot read; each publishes its previous record, if any, until "
            f"uisce-infer redoes it: {shown}{more}"
        )
    if implausible:
        print(
            f"::warning::{len(implausible)} case(s) carry a start_date before "
            f"{EARLIEST_START_YEAR}; no span is measured from one and the site dates the "
            f"notice from first_seen: {', '.join(str(case_id) for case_id in implausible)}"
        )
    if unquotable:
        print(f"{len(unquotable)} recurring window(s) with a value not in the notice's own text:")
        for case_id, missing in unquotable[:UNQUOTABLE_SHOWN]:
            print(f"  {case_id}  {', '.join(missing)}")
    if inferred_first_dates:
        print(
            f"{inferred_first_dates} recurring window(s) took the publication date as their "
            "first date, the text giving none — clamped there anyway, so no figure moves"
        )
    if never_inferred:
        print(
            f"{never_inferred} case(s) have no inference yet ({never_inferred_open} open) — "
            "open ones accrue to now on the site until uisce-infer runs"
        )
    if stale:
        shown = ", ".join(str(case_id) for case_id in stale[:STALE_SHOWN])
        more = f" and {len(stale) - STALE_SHOWN} more" if len(stale) > STALE_SHOWN else ""
        print(
            f"::warning::{len(stale)} case(s) publish a record uisce-infer would redo, "
            f"its description or extractor having changed; each stands until a run "
            f"replaces it: {shown}{more}"
        )

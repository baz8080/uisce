"""A standing notice the feed retitles as its own lift keeps its event
(notes/boil-notices.md, "The feed retitles the notice as its own lift")."""

import sqlite3
from datetime import UTC, datetime

import pytest
from conftest import case_record, make_cases_table
from test_site import NOW, TOWNS
from test_site import _open as open_case

from uisce import pipeline
from uisce.build import create_table
from uisce.replay_lifted_at import replay, run
from uisce.site import as_issued, build_site, collect_lifts, read_lift, select_cases

ISSUED = "Boil Water Notice - Carlow"
LIFTED = "Lifting of The Boil Water Notice - Carlow"
ISSUED_AT = "2026-05-01T09:00:00+00:00"
LIFTED_AT = "2026-05-08T18:00:00+00:00"


def _retitled(**overrides):
    base = {
        "work_category": "boil_notice_lifted",
        "title": LIFTED,
        "start_date": ISSUED_AT,
        "lifted_at": LIFTED_AT,
        "location": "Ardfinnan PWS",
    }
    return open_case(**(base | overrides))


def _standing(**overrides):
    return _retitled(**({"work_category": "boil_notice_issued", "title": ISSUED, "lifted_at": None} | overrides))


def _event(rows, now=NOW):
    county = build_site(rows, now, TOWNS)
    (area,) = county["history"]["Carlow"].values()
    (event,) = area["events"]
    return county["counties"]["Carlow"], event


class TestTheSite:
    @pytest.mark.parametrize(
        "lifted, issued, title",
        [
            ("boil_notice_lifted", "boil_notice_issued", "Boil Water Notice - Carlow"),
            ("consumption_notice_lifted", "consumption_notice_issued", "Do Not Consume Notice - Carlow"),
        ],
    )
    def test_a_retitled_notice_stands_from_its_issue_to_its_lift(self, lifted, issued, title):
        row = as_issued(_retitled(work_category=lifted, title=f"Lifting of {title}"))
        assert (row["work_category"], row["title"]) == (issued, title)
        county, event = _event([row])
        assert (event["title"], event["start"], event["closed"]) == (title, "2026-05-01", "2026-05-08")
        assert event["hours"] == 177
        assert county["open"] == []
        month = county["months"]["2026-05"]
        assert (month["health_n"], month["health_now"]) == (1, 0)

    def test_a_pin_left_as_issued_closes_at_its_siblings_lift(self):
        _, event = _event([as_issued(_retitled()), _standing(id=2)])
        assert (event["pins"], event["closed"], event["hours"]) == (2, "2026-05-08", 177)

    def test_the_hours_printed_are_not_cut_at_the_cap(self):
        row = as_issued(_retitled(lifted_at="2026-06-30T09:00:00+00:00"))
        _, event = _event([row], datetime(2026, 7, 10, tzinfo=UTC))
        assert (event["hours"], event["closed"]) == (60 * 24, "2026-06-30")

    def test_a_separate_lift_dates_from_its_first_sighting(self):
        # Inishturk, 247182: published in October carrying the August issue's date
        assert read_lift(_retitled(lifted_at=None, first_seen=LIFTED_AT)).dated_at.isoformat() == LIFTED_AT
        assert read_lift(_retitled(lifted_at=None)).dated_at.isoformat() == ISSUED_AT

    @pytest.mark.parametrize(
        "lift", [as_issued(_retitled()), _retitled(lifted_at=None, first_seen=LIFTED_AT)], ids=["retitled", "separate"]
    )
    def test_a_notice_issued_again_the_day_after_a_lift_is_open(self, lift):
        again = _standing(id=2, reference_num="CAR2", start_date="2026-05-09T09:00:00+00:00")
        county = build_site([lift, again], NOW, TOWNS)["counties"]["Carlow"]
        assert [notice["ref"] for notice in county["open"]] == ["CAR2"]
        assert county["months"]["2026-05"]["health_now"] == 1

    def test_a_lift_with_no_issue_on_record_is_still_no_event(self):
        row = _retitled(lifted_at=None)
        assert build_site([row], NOW, TOWNS)["history"].get("Carlow", {}) == {}
        assert collect_lifts([row])


class TestTheStamp:
    def _db(self):
        return make_cases_table(sqlite3.connect(":memory:"))

    def _build(self, conn, title, now):
        pipeline.store_cases(conn, [case_record(id=1, title=title, status="Open", start_date=ISSUED_AT)], now)
        pipeline.stamp_lifted_at(conn)
        pipeline.backfill_work_category(conn)
        return conn.execute("SELECT lifted_at FROM cases").fetchone()[0]

    def test_the_first_build_to_see_the_lift_stamps_it_once(self):
        conn = self._db()
        assert self._build(conn, ISSUED, "t1") is None
        assert self._build(conn, LIFTED, "t2") == "t2"
        assert self._build(conn, LIFTED, "t3") == "t2"

    def test_a_notice_issued_again_loses_its_stamp(self):
        conn = self._db()
        self._build(conn, ISSUED, "t1")
        self._build(conn, LIFTED, "t2")
        assert self._build(conn, ISSUED, "t3") is None
        assert self._build(conn, LIFTED, "t4") == "t4"

    def test_two_builds_hand_the_site_the_notice_without_the_lifts_extraction(self, tmp_path):
        db = tmp_path / "uisce.db"
        with sqlite3.connect(db) as conn:
            make_cases_table(conn)
            conn.execute(f"PRAGMA user_version = {pipeline.SCHEMA_VERSION}")
        for title, now in ((ISSUED, "t1"), (LIFTED, LIFTED_AT)):
            record = case_record(id=1, title=title, status="Open", start_date=ISSUED_AT, county="Carlow")
            with sqlite3.connect(db) as conn:
                pipeline.store_cases(conn, [record], now)
            pipeline.backfill(db)
        with sqlite3.connect(db) as conn:
            create_table(conn)
            conn.execute(
                "INSERT INTO inferred_cases (case_id, end_description_hash, end_model, end_prompt_version,"
                " end_source, end_inferred_at) VALUES (1, '', 'rules', 1, 'lifted_immediate', '')"
            )
            (row,) = select_cases(conn)
        assert (row["work_category"], row["title"]) == ("boil_notice_issued", ISSUED)
        assert (row["lifted_at"], row["end_source"]) == (LIFTED_AT, None)

    def test_a_case_first_seen_as_a_lift_is_not_stamped(self):
        assert self._build(self._db(), LIFTED, "t1") is None

    def test_the_replay_fills_only_lifts_with_no_stamp(self, tmp_path):
        conn = self._db()
        conn.executemany(
            "INSERT INTO cases (id, work_category, lifted_at) VALUES (?, ?, ?)",
            [(1, "boil_notice_lifted", None), (2, "boil_notice_lifted", "live"), (3, "boil_notice_issued", None)],
        )
        path = tmp_path / "lifted_at.csv"
        path.write_text("id,lifted_at\n1,old\n2,old\n3,old\n4,old\n")
        assert pipeline.backfill_lifted_at(conn, path) == 1
        stamps = [stamp for (stamp,) in conn.execute("SELECT lifted_at FROM cases ORDER BY id")]
        assert stamps == ["old", "live", None]


class TestTheReplay:
    def _snapshot(self, folder, tag, rows):
        with sqlite3.connect(folder / f"{tag}.db") as conn:
            conn.execute("CREATE TABLE cases (id INTEGER, title TEXT, last_seen TEXT)")
            conn.executemany("INSERT INTO cases VALUES (?, ?, ?)", [(*row, f"read-{tag}") for row in rows])
        return tag, folder / f"{tag}.db"

    def test_a_lift_dates_from_the_first_snapshot_that_shows_it(self, tmp_path):
        snapshots = [
            self._snapshot(tmp_path, "2026-07-06", [(1, ISSUED), (2, LIFTED), (3, ISSUED)]),
            self._snapshot(tmp_path, "2026-07-08", [(1, LIFTED), (2, LIFTED), (3, LIFTED)]),
            self._snapshot(tmp_path, "2026-07-09", [(1, LIFTED), (2, LIFTED), (3, ISSUED)]),
        ]
        assert replay(snapshots) == {1: "read-2026-07-08"}
        out = tmp_path / "lifted_at.csv"
        run(["--snapshots", str(tmp_path), "--out", str(out)])
        assert out.read_text() == "id,lifted_at\n1,read-2026-07-08\n"

    def test_a_release_from_before_last_seen_dates_from_its_tag(self, tmp_path):
        path = tmp_path / "2026-07-06.db"
        with sqlite3.connect(path) as conn:
            conn.execute("CREATE TABLE cases (id INTEGER, title TEXT)")
            conn.execute("INSERT INTO cases VALUES (1, ?)", (LIFTED,))
        issued = self._snapshot(tmp_path, "2026-06-30", [(1, ISSUED)])
        assert replay([issued, ("2026-07-06", path)]) == {1: "2026-07-06T23:59:59+00:00"}

import json
import re
import sqlite3
import xml.etree.ElementTree as ET
from datetime import date, datetime, time, timedelta, timezone

import pytest
from conftest import site_case as _case
from test_pipeline import _cases_db

from uisce.config import BASE_URL
from uisce.pipeline import SCHEMA_VERSION
from uisce.site import (
    CAP_DAYS,
    COLLECTION_START,
    COUNTY_POP,
    SITE_HTML,
    SUPPLY_CUTS,
    UNPLACED,
    UNPLACED_LABEL,
    TownLookup,
    _area_index_html,
    _area_items,
    _back_text,
    _events_html,
    area_index,
    back_key,
    boil_notice_fate,
    build_site,
    classify,
    closed_on,
    collect_lifts,
    count_grade,
    county_events,
    county_slug,
    daily_windows,
    data_horizon,
    describes_recurrence,
    event_area,
    event_windows,
    is_open,
    merge,
    month_bounds,
    month_list,
    norm_scheme,
    notice_paragraphs,
    overlaps,
    paired_lift,
    read_cases,
    recurrence_report,
    recurring_events,
    resolve_case,
    select_cases,
    supply_figures,
    write_site,
)
from uisce.wsz import county_mains_km, read_zones

UTC = timezone.utc
APP = SITE_HTML.read_text()


def _app_fn(name):
    """The body of one function in site.html's inline script."""
    body = APP[APP.index(f"function {name}(") :]
    return body[: body.index("\n}\n")]


def _utc(iso):
    return datetime.fromisoformat(iso).astimezone(UTC)


def _open(**overrides):
    """A case that is open by every reading: the feed says so and its text has
    reported no end. The default fixture carries a completion, and since
    2026-09-05 a passed completion closes a case whatever `status` says, so
    `_case(status="Open")` is a *contradiction*, not shorthand for open."""
    base = dict(
        status="Open",
        notice_to_end_seconds=None,
        end_source="not_found",
        end_local_date=None,
        end_local_time=None,
    )
    return _case(**(base | overrides))


def _scheduled(**overrides):
    """Closed with a scheduled end only, so closed_at is its only close date."""
    return _case(**({"end_source": "scheduled_end_with_time"} | overrides))


NOW = datetime(2026, 5, 10, tzinfo=UTC)
# 00:00 on 1 May in Dublin; the fixture's own start is 01:00 Irish time
MAY_1 = "2026-04-30T23:00:00+00:00"

# one Small Area of 1,000 people sitting right on the test pin, inside a Co.
# Carlow settlement; the pin therefore lands in the town, not the unplaced bucket
TOWNS = TownLookup([("SA1", "T1", "Testtown", "Carlow", 52.836, -6.926, 1000)])


class TestClassify:
    def test_hard_category_is_outage_even_if_marked_planned(self):
        assert classify(_case(work_category="burst_main", work_type="Planned")) == "outage"

    def test_unplanned_repair_is_outage_but_planned_is_not(self):
        assert classify(_case(work_category="mains_repair", work_type=None)) == "outage"
        assert classify(_case(work_category="mains_repair", work_type="Planned")) == "maintenance"

    def test_non_disruptive_activity_never_accrues_as_outage(self):
        assert classify(_case(work_category="leak_detection")) == "maintenance"
        assert classify(_case(work_category="hydrant_repair")) == "maintenance"

    def test_a_reported_disruption_under_investigation_is_an_outage(self):
        assert classify(_case(work_category="investigation")) == "outage"
        assert classify(_case(work_category="investigation", work_type=None)) == "outage"
        assert classify(_case(work_category="investigation", work_type="Planned")) == "maintenance"

    def test_quality_beats_works_and_lift_notices_are_ignored(self):
        assert classify(_case(work_category="boil_notice_issued")) == "quality"
        assert classify(_case(work_category="discolouration")) == "quality"
        assert classify(_case(work_category="boil_notice_lifted")) is None

    def test_the_feed_health_flags_do_not_override_the_category(self):
        """Measured 2026-08-18: both flags are redundant with the category, and
        do_not_drink is additionally wrong on 9 cases whose descriptions never
        mention drinking water. Reading them turned ordinary burst mains into
        quality events, where they accrued no downtime at all."""
        assert classify(_case(work_category="burst_main", do_not_drink=1)) == "outage"
        assert classify(_case(work_category="burst_main", boil_water_notice=1)) == "outage"
        assert (
            classify(_case(work_category="mains_repair", work_type=None, do_not_drink=1))
            == "outage"
        )
        # the categories still carry it, which is the whole point
        assert (
            classify(_case(work_category="consumption_notice_issued", do_not_drink=0)) == "quality"
        )

    def test_restriction_flags_are_degraded(self):
        assert classify(_case(work_category=None, work_type=None, reduced_pressure=1)) == "degraded"

    def test_a_lifted_do_not_consume_notice_is_not_an_event(self):
        # the lift is good news, like boil_notice_lifted. One of these was stored
        # as an *issued* do-not-consume notice, inverting its meaning and knocking
        # a grade off Cork.
        assert classify(_case(work_category="consumption_notice_lifted")) is None

    def test_a_scheduled_repeating_window_is_a_restriction_whatever_the_title(self):
        """The title alone was deciding this, and Uisce uses two for one
        situation: the same Donegal villages under the same nightly 10pm-7am
        regime were published as "Water Conservation" in April, accruing nothing,
        and as "Reservoir Interruption" in June and July, accruing 949,824
        person-hours and topping the national ranking."""
        assert classify(_case(work_category="reservoir_interruption")) == "outage"
        assert classify(_case(work_category="reservoir_interruption"), recurring=True) == "degraded"
        assert classify(_case(work_category="burst_main"), recurring=True) == "degraded"
        assert (
            classify(_case(work_category="mains_repair", work_type=None), recurring=True)
            == "degraded"
        )

    def test_a_repeating_window_never_promotes_something_that_was_not_an_outage(self):
        """A nightly leak-detection round is still works, not a restriction."""
        assert classify(_case(work_category="leak_detection"), recurring=True) == "maintenance"
        assert classify(_case(work_category="essential_works"), recurring=True) == "maintenance"
        assert classify(_case(work_category="boil_notice_issued"), recurring=True) == "quality"

    def test_the_notice_text_can_correct_the_feed_to_low_pressure(self):
        """Two Reservoir Interruption notices describe only low pressure. The
        pipeline sets reduced_pressure from the text, and classify already reads
        that flag ahead of the hard categories, so no severity rule is needed."""
        assert (
            classify(_case(work_category="reservoir_interruption", reduced_pressure=1))
            == "degraded"
        )

    def test_an_unclassifiable_title_does_not_accrue_as_an_outage(self):
        # NULL work_category used to group with the unplanned repairs and accrue
        # full supply downtime, so every spelling the rule table missed — a bare
        # reference number, a title of literally "unknown" — invented a national
        # outage. Nothing is evidenced by an unparseable title, so nothing accrues.
        assert classify(_case(work_category=None, work_type=None)) == "maintenance"
        assert classify(_case(work_category=None, work_type="Unplanned")) == "maintenance"


class TestBoilNoticeFate:
    """The whole boil-notice policy. See notes/boil-notices.md."""

    def _notice(self, **overrides):
        # no extracted end, as no real boil notice has one: the end is
        # published as a separate lift case, never in this notice's text
        defaults = {
            "work_category": "boil_notice_issued",
            "boil_water_notice": 1,
            "notice_to_end_seconds": None,
            "end_source": "not_found",
            "end_local_date": None,
            "status": "Open",
        }
        return _case(**(defaults | overrides))

    def test_paired_lift_gives_the_real_end(self):
        lifts = {
            ("Carlow", "boil_notice_lifted"): [("somewhere", _utc("2026-05-04T09:00:00+00:00"))]
        }
        outcome, (_, end) = boil_notice_fate(self._notice(), lifts, NOW)
        assert outcome == "paired"
        assert end == _utc("2026-05-04T09:00:00+00:00")

    def test_recent_unpaired_notice_still_accrues(self):
        """9 days old at NOW: 'Open' is plausible, so it runs to now."""
        outcome, (_, end) = boil_notice_fate(self._notice(), {}, NOW)
        assert outcome == "accrue"
        assert end == NOW

    def test_stale_open_notice_is_excluded_not_accrued(self):
        """Older than CAP_DAYS with no lift: the feed's 'Open' is not credible.

        Case 221165 sat 'Open' from 2025-11-13 while its own description said it
        had been lifted; accruing these fabricated ~37 days of quality downtime.
        """
        old = self._notice(start_date="2026-01-01T00:00:00+00:00")
        assert boil_notice_fate(old, {}, NOW) == ("exclude", None)

    def test_stale_notice_with_a_lift_is_still_paired(self):
        """Exclusion must not beat a real end signal."""
        old = self._notice(start_date="2026-01-01T00:00:00+00:00")
        lifts = {
            ("Carlow", "boil_notice_lifted"): [("somewhere", _utc("2026-01-05T00:00:00+00:00"))]
        }
        outcome, (_, end) = boil_notice_fate(old, lifts, NOW)
        assert outcome == "paired"
        assert end == _utc("2026-01-05T00:00:00+00:00")

    def test_closed_notice_without_a_lift_gets_no_end(self):
        closed = self._notice(status="Closed")
        assert boil_notice_fate(closed, {}, NOW) == ("closed_no_signal", None)

    def test_lift_before_the_pin_start_clamps_to_the_token_second(self):
        """Multi-pin lifts publish untidily; a negative duration must not result,
        and nor may a zero-length one, which drops the notice from its month."""
        lifts = {
            ("Carlow", "boil_notice_lifted"): [("somewhere", _utc("2026-04-30T00:00:00+00:00"))]
        }
        outcome, (_, end) = boil_notice_fate(self._notice(), lifts, NOW)
        assert outcome == "paired"
        assert end == _utc("2026-05-01T00:00:01+00:00")

    def test_a_late_lift_reports_the_real_end_uncapped(self):
        """`boil_notice_fate` answers when the notice ended, which is a different
        question from what it may charge. The cap is the caller's (`charged_end`),
        so this reports the lift itself — which is what lets the health marker
        stand on the evidence while the arithmetic stays bounded."""
        lifts = {
            ("Carlow", "boil_notice_lifted"): [("somewhere", _utc("2026-05-21T00:00:00+00:00"))]
        }
        outcome, (in_force, end) = boil_notice_fate(self._notice(), lifts, NOW)
        assert outcome == "paired"
        # the marker stands to the lift itself, 20 days out...
        assert in_force == [(_utc("2026-05-01T00:00:00+00:00"), _utc("2026-05-21T00:00:00+00:00"))]
        # ...while the charge stops at the cap
        assert end == _utc("2026-05-01T00:00:00+00:00") + timedelta(days=CAP_DAYS)

    def test_a_lift_of_the_other_kind_never_pairs(self):
        """A do-not-consume lift for the same scheme is a different notice's end;
        pairing across kinds would close a boil notice a lift never mentioned."""
        lifts = {
            ("Carlow", "consumption_notice_lifted"): [
                ("somewhere", _utc("2026-05-04T09:00:00+00:00"))
            ]
        }
        outcome, _ = boil_notice_fate(self._notice(), lifts, NOW)
        assert outcome == "accrue"

    def test_an_advance_dated_notice_never_accrues_backwards(self):
        """The other end of the same clamp. The feed publishes notices dated ahead
        of publication and leaves them 'Open'; min(now, start + cap) alone puts the
        end before the start, which the clipped county arithmetic never sees but
        the area history prints as "-240h so far"."""
        future = self._notice(start_date="2026-05-20T00:00:00+00:00")
        outcome, (_, end) = boil_notice_fate(future, {}, NOW)
        assert outcome == "accrue"
        assert end == _utc("2026-05-20T00:00:00+00:00")


class TestCountGrade:
    def test_the_bands_meet_where_they_say_they_do(self):
        for cut, above, below in (
            (2, "A", "B"),
            (3, "B", "C"),
            (4, "C", "D"),
            (6, "D", "E"),
            (8, "E", "F"),
        ):
            assert count_grade(cut - 0.001) == above
            assert count_grade(cut) == below

    def test_more_notices_is_a_worse_letter(self):
        assert count_grade(0) == "A"
        assert count_grade(11.46) == "F"


class TestIntervals:
    def test_merge_joins_overlaps(self):
        intervals = merge(
            [
                (_utc("2026-05-01T00:00"), _utc("2026-05-01T12:00")),
                (_utc("2026-05-01T06:00"), _utc("2026-05-02T00:00")),
            ]
        )
        assert intervals == [[_utc("2026-05-01T00:00"), _utc("2026-05-02T00:00")]]

    def test_overlaps_is_half_open(self):
        intervals = [(_utc("2026-05-01T00:00"), _utc("2026-05-02T00:00"))]
        assert overlaps(intervals, _utc("2026-05-01T18:00"), _utc("2026-05-03T00:00"))
        assert not overlaps(intervals, _utc("2026-05-02T00:00"), _utc("2026-05-03T00:00"))
        assert not overlaps(intervals, _utc("2026-04-30T00:00"), _utc("2026-05-01T00:00"))


class TestRestampedStart:
    """build.py measures a span from the start it pinned at first inference; the
    feed can re-stamp start_date after that."""

    @staticmethod
    def _restamped(**overrides):
        # completion at 12:00 Irish time on 5 May is 11:00 UTC, 98h after the pinned start
        base = dict(
            start_date="2026-05-05T09:00:00+00:00",
            end_input_start_date="2026-05-01T09:00:00+00:00",
            notice_to_end_seconds=98 * 3600.0,
            end_local_date="2026-05-05",
            end_local_time="12:00",
        )
        return _case(**(base | overrides))

    def test_the_span_runs_from_the_start_it_was_measured_from(self):
        case = resolve_case(self._restamped(), {}, NOW)
        assert case.intervals == [
            (_utc("2026-05-01T09:00:00+00:00"), _utc("2026-05-05T11:00:00+00:00"))
        ]
        assert case.start == _utc("2026-05-01T09:00:00+00:00")

    def test_the_charged_hours_stop_at_the_notice_own_end(self):
        month = build_site([self._restamped()], AFTER_MAY)["counties"]["Carlow"]
        month = month["months"]["2026-05"]
        assert [d[0] for d in month["days"][:5]] == ["outage"] * 5
        assert [d[0] for d in month["days"][5:9]] == [""] * 4

    def test_every_surface_dates_the_event_from_the_same_start(self):
        # re-stamped forward a month: the hours, the history, the top ten and
        # the completion median all belong to the pinned month
        row = self._restamped(start_date="2026-06-05T09:00:00+00:00")
        site = build_site([row], datetime(2026, 7, 5, tzinfo=UTC), TOWNS)
        record = site["history"]["Carlow"]["T1"]["events"][0]
        assert record["start"] == "2026-05-01" and record["end"] == "2026-05-05"
        assert site["top"]["2026-05"][0]["start"] == "2026-05-01"
        months = site["counties"]["Carlow"]["months"]
        assert months["2026-05"]["completed_n"] == 1
        assert months["2026-06"]["completed_n"] == 0
        assert months["2026-06"]["events"]["outage"] == 0

    def test_a_recurring_window_is_clipped_to_the_pinned_start(self):
        row = self._restamped(
            start_date="2026-05-03T09:00:00+00:00",
            end_source="scheduled_end_with_time",
            end_local_date="2026-05-05",
            end_local_time="07:00",
            notice_to_end_seconds=(3 * 24 + 21) * 3600.0,
            end_recurrence="daily",
            end_window_open="22:00",
            end_window_close="07:00",
            end_window_first_date="2026-05-01",
        )
        case = resolve_case(row, {}, NOW, recurring=True)
        assert case.rec == "expanded"
        assert case.intervals[0][0] >= case.start == _utc("2026-05-01T09:00:00+00:00")
        assert len(case.intervals) == 4


class TestImplausibleStart:
    """Case 241224: the feed carried a start in year 0206, with a completion
    its sibling pins and its own first sighting put on 10 August 2026."""

    @staticmethod
    def _typo(**overrides):
        # build.py measures no span from such a start; the completion is 11:00 UTC
        base = dict(
            id=2,
            start_date="0206-05-05T09:00:00+00:00",
            first_seen="2026-05-05T12:00:00+00:00",
            notice_to_end_seconds=None,
            end_local_date="2026-05-05",
            end_local_time="12:00",
        )
        return _case(**(base | overrides))

    def test_the_notice_is_dated_from_its_first_sighting(self):
        case = resolve_case(self._typo(), {}, NOW)
        assert case.start == _utc("2026-05-05T12:00:00+00:00")

    def test_it_counts_as_a_notice_that_reported_no_end(self):
        rows = [_case(id=1, reference_num="CAR1"), self._typo(reference_num="CAR2")]
        site = build_site(rows, NOW, TOWNS)
        month = site["counties"]["Carlow"]["months"]["2026-05"]
        assert month["no_end_n"] == 1 and month["completed_n"] == 1
        event = next(e for e in site["history"]["Carlow"]["T1"]["events"] if e["ref"] == "CAR2")
        assert event["start"] == "2026-05-05"
        assert not {"from", "end", "hours"} & set(event)

    def test_a_sibling_pin_with_a_real_start_keeps_the_event_measured(self):
        sibling = _case(
            id=1,
            start_date="2026-05-05T09:00:00+00:00",
            notice_to_end_seconds=2 * 3600.0,
            end_local_date="2026-05-05",
            end_local_time="12:00",
        )
        event = _history([self._typo(), sibling])[0]
        assert event["start"] == "2026-05-05" and event["hours"] == 2.0

    def test_a_span_measured_from_it_by_an_older_build_is_not_read(self):
        # a UI deploy builds from the current release, inferred_cases included
        stale = self._typo(
            reference_num="CAR2",
            notice_to_end_seconds=57433710600.0,
            end_input_start_date="0206-05-05T09:00:00+00:00",
        )
        rows = [_case(id=1, reference_num="CAR1"), stale]
        event = next(e for e in _history(rows) if e["ref"] == "CAR2")
        assert event["start"] == "2026-05-05"
        assert not {"from", "end", "hours"} & set(event)

    def test_an_end_in_the_same_wrong_year_is_dated_from_the_sighting(self):
        rows = [
            _case(id=1, reference_num="CAR1"),
            self._typo(reference_num="CAR2", end_local_date="0206-05-05"),
        ]
        event = next(e for e in _history(rows) if e["ref"] == "CAR2")
        assert event["start"] == "2026-05-05"
        assert not {"from", "end"} & set(event)

    def test_with_no_sighting_either_it_is_not_an_event(self):
        assert resolve_case(self._typo(first_seen=None), {}, NOW) is None

    def test_a_lift_is_dated_the_same_way(self):
        lift = self._typo(work_category="boil_notice_lifted", location="Ardfinnan PWS")
        assert collect_lifts([lift]) == {
            ("Carlow", "boil_notice_lifted"): [("ardfinnan", _utc("2026-05-05T12:00:00+00:00"))]
        }
        assert collect_lifts([lift | {"first_seen": None}]) == {}


class TestMonths:
    def test_month_list_spans_year_boundary(self):
        months = month_list(datetime(2026, 11, 20, tzinfo=UTC), datetime(2027, 1, 5, tzinfo=UTC))
        assert months == ["2026-11", "2026-12", "2027-01"]

    def test_month_bounds_december(self):
        lo, hi = month_bounds("2026-12")
        assert (lo.month, hi.year, hi.month) == (12, 2027, 1)


class TestDublinDays:
    """Months and days are cut at Dublin midnight, and every date printed is Dublin's."""

    # 00:30 Irish time on 1 July
    JULY_1 = "2026-06-30T23:30:00+00:00"

    def _july_case(self, **overrides):
        return _case(
            **(
                {
                    "start_date": self.JULY_1,
                    "notice_to_end_seconds": 1800.0,
                    "end_local_date": "2026-07-01",
                    "end_local_time": "01:00",
                }
                | overrides
            )
        )

    def test_a_summer_month_starts_at_dublin_midnight(self):
        assert month_bounds("2026-07") == (
            _utc("2026-06-30T23:00:00+00:00"),
            _utc("2026-07-31T23:00:00+00:00"),
        )
        assert month_bounds("2026-01")[0] == _utc("2026-01-01T00:00:00+00:00")

    def test_the_month_list_reads_dublin_months(self):
        aug_1 = _utc("2026-07-31T23:30:00+00:00")
        assert month_list(aug_1, aug_1) == ["2026-08"]

    def test_a_notice_after_midnight_on_the_1st_is_filed_under_the_new_month(self):
        site = build_site([self._july_case()], datetime(2026, 7, 15, tzinfo=UTC), TOWNS)
        months = site["counties"]["Carlow"]["months"]
        assert months["2026-06"]["outage_notices"] == 0
        assert months["2026-07"]["outage_notices"] == 1
        assert not any(sev for (sev,) in months["2026-06"]["days"])
        assert months["2026-07"]["days"][0] == ["outage"]
        event = site["history"]["Carlow"]["T1"]["events"][0]
        assert (event["start"], event["closed"]) == ("2026-07-01", "2026-07-01")

    def test_an_open_notice_is_dated_on_dublin_s_calendar(self):
        row = _open(start_date=self.JULY_1)
        county = build_site([row], datetime(2026, 7, 2, tzinfo=UTC), TOWNS)["counties"]["Carlow"]
        assert county["open"][0]["since"] == "2026-07-01"

    def test_closed_at_is_dated_in_dublin_like_every_other_close(self):
        row = _scheduled(closed_at="2026-07-31T23:30:00+00:00")
        now = datetime(2026, 8, 5, tzinfo=UTC)
        assert closed_on(row, now, _utc(row["start_date"])) == "2026-08-01"
        assert closed_on(row | {"closed_at": "2026-07-17"}, now, _utc(row["start_date"])) == (
            "2026-07-17"
        )

    def test_the_clock_change_months_keep_every_day(self):
        months = build_site([_case()], datetime(2027, 3, 31, 12, tzinfo=UTC), TOWNS)["counties"][
            "Carlow"
        ]["months"]
        assert len(months["2026-10"]["days"]) == len(months["2027-03"]["days"]) == 31

    def test_july_is_finished_in_the_first_hour_of_august(self):
        site = build_site([_case()], _utc("2026-07-31T23:30:00+00:00"), TOWNS)
        assert "2026-07" in site["top"]

    def test_the_app_reads_today_in_dublin(self):
        assert "const today = irishNow().slice(0, 10);" in APP


class TestSchemePairing:
    def test_norm_scheme_strips_boilerplate(self):
        assert norm_scheme("Ardfinnan Regional Public Water Supply") == "ardfinnan"
        assert norm_scheme("Castlerea PWS") == "castlerea"
        assert norm_scheme(None) == ""

    def test_paired_lift_matches_scheme_within_tolerance(self):
        key = ("Tipperary", "boil_notice_lifted")
        lifts = {key: [("ardfinnan", _utc("2026-06-23T10:00"))]}
        start = _utc("2026-06-07T00:00")
        assert paired_lift(lifts, key, "Ardfinnan PWS", start) is not None
        # a lift long before the issue is a different, older notice
        early = {key: [("ardfinnan", _utc("2026-05-01T00:00"))]}
        assert paired_lift(early, key, "Ardfinnan PWS", start) is None
        # a do-not-consume lift naming the same scheme is a different notice's end
        other = {
            ("Tipperary", "consumption_notice_lifted"): [("ardfinnan", _utc("2026-06-23T10:00"))]
        }
        assert paired_lift(other, key, "Ardfinnan PWS", start) is None


class TestTownPlacement:
    TOWNS = TownLookup(
        [
            ("SA1", "T1", "Small", "Carlow", 52.836, -6.926, 100),
            ("SA2", "T2", "Big", "Carlow", 52.846, -6.926, 900),
            ("SA3", "T1", "Small", "Carlow", 52.830, -6.926, 50),
        ]
    )

    def test_a_pin_lands_in_the_area_of_its_nearest_small_area(self):
        assert self.TOWNS.place(52.837, -6.926, "Carlow") == "T1"
        # nearer the smaller area's centroid than the bigger one's: size is not read
        assert self.TOWNS.place(52.842, -6.926, "Carlow") == "T2"

    def test_a_distant_pin_is_placed_within_8km(self):
        assert self.TOWNS.place(52.900, -6.926, "Carlow") == "T2"

    def test_a_very_remote_pin_is_unplaced(self):
        assert self.TOWNS.place(54.5, -8.5, "Carlow") == UNPLACED

    def test_a_pin_nearest_another_county_is_unplaced_not_rehomed(self):
        """The feed's county and its own pin disagree; naming the nearest area that
        *is* in the county would hide that."""
        towns = TownLookup(
            [
                ("SA1", "T1", "Blessington", "Wicklow", 53.170, -6.533, 1000),
                ("SA2", "T2", "Kilcullen", "Kildare", 53.130, -6.745, 100),
            ]
        )
        assert towns.place(53.171, -6.535, "Kildare") == UNPLACED
        assert towns.place(53.171, -6.535, "Wicklow") == "T1"

    def test_an_area_s_population_is_the_sum_of_its_small_areas(self):
        assert self.TOWNS.pop["T1"] == 150 and self.TOWNS.pop["T2"] == 900


class TestBuildSite:
    def test_an_outage_is_counted_and_timed_and_nothing_is_estimated(self):
        site = build_site([_case()], NOW)
        month = site["counties"]["Carlow"]["months"]["2026-05"]
        assert month["events"]["outage"] == 1
        assert not {"person_h", "period_h", "availability", "grade"} & set(month)
        assert month["median_completion_h"] == 24.0
        assert month["completed_n"] == 1
        assert site["national"]["2026-05"]["median_completion_h"] == 24.0

    def test_scheduled_end_colours_its_day_but_stays_out_of_the_headline(self):
        # a scheduled finish is a published plan, not evidence the works ended
        # then, so it must not be pooled into the completion median
        rows = [_case(end_source="scheduled_end_with_time")]
        month = build_site(rows, NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["days"][0] == ["outage"]
        assert month["median_completion_h"] is None
        assert month["completed_n"] == 0
        assert month["median_scheduled_h"] == 24.0
        assert month["scheduled_n"] == 1

    def test_headline_median_ignores_scheduled_ends(self):
        # pooling would give median 13h; the observed-only headline is 2h
        rows = [
            _case(id=1, reference_num="CAR1", notice_to_end_seconds=2 * 3600),
            _case(
                id=2,
                reference_num="CAR2",
                full_lat=52.900,
                end_source="scheduled_end_with_time",
                notice_to_end_seconds=24 * 3600,
            ),
        ]
        month = build_site(rows, NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["median_completion_h"] == 2.0
        assert month["completed_n"] == 1
        assert month["scheduled_n"] == 1

    def test_multi_pin_event_counts_once(self):
        rows = [_case(id=1), _case(id=2, full_lat=52.837)]
        month = build_site(rows, NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["events"]["outage"] == 1

    def test_a_closed_case_without_an_end_is_counted_with_no_length(self):
        rows = [
            _case(id=1, reference_num="CAR1"),  # observed, 24h
            _case(
                id=2,
                reference_num="CAR2",
                full_lat=52.900,
                status="Closed",
                start_date="2026-05-03T00:00:00+00:00",
                notice_to_end_seconds=None,
                end_source="not_found",
                end_local_date=None,
            ),
        ]
        month = build_site(rows, NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["events"]["outage"] == 2
        assert [d[0] for d in month["days"][2:4]] == ["outage", ""]
        assert month["median_completion_h"] == 24.0
        assert (month["completed_n"], month["no_end_n"]) == (1, 1)

    def test_a_case_ended_before_publication_is_dated_by_its_publication(self):
        """The negative-span family: build.py nulls the span when the reported end
        precedes publication. A stale 'Open' must not turn that into days of
        fabricated downtime, and with no length to charge, its one day is the
        day the notice went up."""
        rows = [
            _case(id=1, reference_num="CAR1"),
            _case(
                id=2,
                reference_num="CAR2",
                full_lat=52.900,
                status="Open",
                start_date="2026-05-09T00:00:00+00:00",
                notice_to_end_seconds=None,
                end_source="completion_update",
                end_local_date="2026-05-05",
                end_local_time="00:00",
            ),
        ]
        month = build_site(rows, NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["events"]["outage"] == 2
        assert month["no_end_n"] == 1
        assert month["median_completion_h"] == 24.0
        assert [d[0] for d in month["days"][3:9]] == ["", "", "", "", "", "outage"]

    def test_open_case_with_no_signal_at_all_runs_to_now(self):
        # end_source None = downloaded since the last uisce-infer run
        for source in ("not_found", None):
            row = _case(
                status="Open", notice_to_end_seconds=None, end_source=source, end_local_date=None
            )
            assert resolve_case(row, {}, NOW).intervals == [(_utc(row["start_date"]), NOW)]
            month = build_site([row], NOW)["counties"]["Carlow"]["months"]["2026-05"]
            assert [d[0] for d in month["days"][:9]] == ["outage"] * 9

    def test_open_boil_notice_is_closed_by_its_paired_lift(self):
        issue = _case(
            work_category="boil_notice_issued",
            boil_water_notice=1,
            status="Open",
            notice_to_end_seconds=None,
            location="Ardfinnan Public Water Supply",
            reference_num="TIP1",
        )
        lift = _case(
            id=99,
            work_category="boil_notice_lifted",
            status="Closed",
            notice_to_end_seconds=None,
            location="Ardfinnan Regional Water Supply Scheme",
            reference_num="TIP2",
            start_date="2026-05-03T00:00:00+00:00",
        )
        month = build_site([issue, lift], NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["events"]["quality"] == 1
        # interval closed at the lift, not running to "now": an unpaired open
        # notice would still be in force on the 10th and read health_now == 1
        assert month["health_now"] == 0
        # quality never colours a bar — the healthmark carries it
        assert month["days"][1][0] == ""
        assert month["health_n"] == 1

    def test_open_consumption_notice_is_closed_by_its_paired_lift(self):
        """Do-not-consume notices are published exactly like boil notices: the
        issue never states its own end and the lift is a separate case with a
        fresh reference_num. Before this they could never be paired at all and
        ran to the 14-day cap regardless of a lift sitting right there."""
        issue = _case(
            work_category="consumption_notice_issued",
            do_not_drink=1,
            status="Open",
            notice_to_end_seconds=None,
            # as all 7 on file are: the end is a different case, so there is
            # nothing in this notice's own text for the extraction to find
            end_source="not_found",
            end_local_date=None,
            location="Coolineagh Public Water Supply",
            reference_num="COR1",
        )
        lift = _case(
            id=99,
            work_category="consumption_notice_lifted",
            status="Closed",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            location="Coolineagh PWS",
            reference_num="COR2",
            start_date="2026-05-03T00:00:00+00:00",
        )
        month = build_site([issue, lift], NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["events"]["quality"] == 1
        # closed at the lift: an unpaired open notice would still be in force
        assert month["health_now"] == 0
        assert month["health_n"] == 1

    def test_a_long_running_consumption_notice_is_capped_at_its_lift(self):
        """The class where this bites hardest: Whiddy Island has been Open since
        2022 and Dursey since 2024, and their capped intervals predate collection
        precisely because the cap holds. An uncapped paired lift would drag one
        of them forward over every month on the site at once."""
        issue = _case(
            work_category="consumption_notice_issued",
            status="Open",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            start_date="2026-04-21T00:00:00+00:00",
            location="Whiddy Island",
            reference_num="COR1",
        )
        lift = _case(
            id=99,
            work_category="consumption_notice_lifted",
            status="Closed",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            location="Whiddy Island",
            reference_num="COR2",
            start_date="2026-05-09T00:00:00+00:00",
        )
        months = build_site([issue, lift], NOW)["counties"]["Carlow"]["months"]
        # the cap itself (21 April + 14 days, not the 9 May lift) is asserted at
        # the boil_notice_fate level; here the event stays confined to the
        # months the charge touches, and colours no bar in either
        assert [months[ym]["events"]["quality"] for ym in ("2026-04", "2026-05")] == [1, 1]
        assert not any(d[0] == "quality" for m in months.values() for d in m["days"])

    def test_the_cap_bounds_the_arithmetic_but_not_the_health_marker(self):
        """The other half of the cap. Capping what a notice charges must not
        quietly withdraw the drinking-water warning from months its own lift
        proves it was standing — the grade was unbundled from the health notice
        exactly because a person-hours instrument is the wrong one for it. Here
        the lift lands two months out: the charge stops at 14 days, the marker
        does not."""
        issue = _case(
            work_category="consumption_notice_issued",
            status="Open",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            start_date="2026-05-01T00:00:00+00:00",
            location="Whiddy Island",
            reference_num="COR1",
        )
        lift = _case(
            id=99,
            work_category="consumption_notice_lifted",
            status="Closed",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            location="Whiddy Island",
            reference_num="COR2",
            start_date="2026-07-05T00:00:00+00:00",
        )
        july = datetime(2026, 7, 15, tzinfo=UTC)
        months = build_site([issue, lift], july)["counties"]["Carlow"]["months"]
        # in force 1 May - 5 July per the lift, so every one of those months
        # carries the marker
        assert [months[ym]["health_n"] for ym in ("2026-05", "2026-06", "2026-07")] == [1, 1, 1]
        # but the charge still stops at the cap: 14 days in May, nothing after
        assert months["2026-06"]["events"] == {
            "outage": 0,
            "quality": 0,
            "degraded": 0,
            "maintenance": 0,
        }

    def test_a_notice_already_over_at_publication_does_not_take_a_later_lift(self):
        """A lift is only an end for a notice that was still running. This one's
        own text reported an end before it was published (`lifted_immediate`), so
        pairing it to a lift eight days later would invent the eight days — the
        fabrication ended_by_publication exists to refuse. It keeps the token
        footprint instead, and the lift still ends whatever it really ended."""
        issue = _case(
            work_category="consumption_notice_issued",
            status="Open",
            notice_to_end_seconds=None,
            end_source="lifted_immediate",
            location="Somewhere",
            reference_num="COR1",
        )
        lift = _case(
            id=99,
            work_category="consumption_notice_lifted",
            status="Closed",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            location="Somewhere",
            reference_num="COR2",
            start_date="2026-05-09T00:00:00+00:00",
        )
        lifts = {
            ("Carlow", "consumption_notice_lifted"): [
                (norm_scheme(lift["location"]), _utc(lift["start_date"]))
            ]
        }
        case = resolve_case(issue, lifts, NOW)
        # the token footprint survives the available lift: pairing was refused
        assert case.intervals[0][1] - case.intervals[0][0] == timedelta(seconds=1)

    def test_health_now_separates_a_standing_notice_from_a_lifted_one(self):
        """health_n counts notices active at any point in the month, which the
        front end was reading as "right now" — a notice lifted on the 3rd went on
        saying the water may not be safe on the 25th. health_now is the live
        count. It is inclusive of the interval end because an ongoing notice
        accrues to exactly `now`, and a half-open test calls those lifted."""
        base = dict(
            work_category="consumption_notice_issued",
            status="Open",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            reference_num="COR1",
        )
        standing = _case(**base, start_date="2026-05-05T00:00:00+00:00")
        month = build_site([standing], NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert (month["health_n"], month["health_now"]) == (1, 1)

        # same notice, lifted on the 3rd: still a fact about May, not about now
        lifted = _case(**base, start_date="2026-05-01T00:00:00+00:00")
        lift = _case(
            id=99,
            work_category="consumption_notice_lifted",
            status="Closed",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            reference_num="COR2",
            start_date="2026-05-03T00:00:00+00:00",
        )
        month = build_site([lifted, lift], NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert (month["health_n"], month["health_now"]) == (1, 0)

    def test_an_unpaired_consumption_notice_is_not_excluded_as_stale(self):
        """The deliberate half-measure. Boil notices older than CAP_DAYS with no
        lift are dropped, because case 221165 sat 'Open' while its own text said
        it had been lifted — status contradicted by evidence. No do-not-consume
        notice on file does that: Whiddy Island (Open since 2022) names a real,
        unlifted water-quality failure. So these keep accruing to the cap and
        keep their marker, rather than vanishing on an assumption."""
        stale = _case(
            work_category="consumption_notice_issued",
            do_not_drink=1,
            status="Open",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            start_date="2026-05-01T00:00:00+00:00",
            reference_num="COR1",
        )
        month = build_site([stale], NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["events"]["quality"] == 1
        assert month["health_n"] == 1
        # still accruing, which is the half of the boil policy that was not
        # taken: excluded-as-stale would read health_now == 0
        assert month["health_now"] == 1

    def test_days_before_collection_start_are_no_data(self):
        site = build_site([_case()], NOW)
        april = site["counties"]["Carlow"]["months"]["2026-04"]
        assert april["days"][0] == ["nd"]  # Apr 1
        assert april["days"][19][0] != "nd"  # Apr 20

    def test_future_scheduled_end_colours_no_day_beyond_now(self):
        rows = [
            _case(
                start_date="2026-05-09T00:00:00+00:00",
                notice_to_end_seconds=10 * 86400.0,
                status="Open",
            )
        ]
        month = build_site(rows, NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert [d[0] for d in month["days"][8:11]] == ["outage", "outage", "outage"]
        # the future part of the month is drawn as such client-side, not cleared
        assert month["days_elapsed"] == 10 and month["clear_days"] == 8

    def test_towns_are_absent_without_a_lookup(self):
        assert build_site([_case()], NOW)["counties"]["Carlow"]["towns"] == {}


class TestTownBreakdown:
    def _town(self, rows, code="T1", month_key="2026-05", towns=TOWNS):
        county = build_site(rows, NOW, towns)["counties"]["Carlow"]
        return county["towns"][code]["months"][month_key], county["towns"][code]

    def test_an_area_carries_its_census_population_and_its_counts(self):
        month, town = self._town([_case()])
        assert town["pop"] == 1000
        assert month == {"events": {"outage": 1}, "resolved_n": 1}

    def test_towns_carry_no_letter_grade(self):
        month, _ = self._town([_case()])
        assert "grade" not in month

    def test_a_town_only_appears_in_months_it_had_a_case(self):
        _, town = self._town([_case()])
        assert list(town["months"]) == ["2026-05"]

    def test_each_pin_is_counted_in_the_area_it_was_placed_in(self):
        towns = TownLookup(
            [
                ("SA1", "T1", "Testtown", "Carlow", 52.836, -6.926, 1000),
                ("SA2", "T2", "Otherton", "Carlow", 52.900, -6.926, 400),
            ]
        )
        rows = [_case(id=1), _case(id=2, reference_num="CAR2", full_lat=52.899)]
        county = build_site(rows, NOW, towns)["counties"]["Carlow"]
        assert county["towns"]["T1"]["months"]["2026-05"]["events"] == {"outage": 1}
        assert county["towns"]["T2"]["months"]["2026-05"]["events"] == {"outage": 1}

    def test_a_pin_nearest_another_county_is_unplaced_with_no_population(self):
        """The feed's county and its own coordinates disagree for ~1.5% of
        case-months. The row carries its counts and no area's population."""
        towns = TownLookup([("SA1", "T1", "Over the border", "Wicklow", 52.836, -6.926, 1000)])
        county = build_site([_case()], NOW, towns)["counties"]["Carlow"]
        area = county["towns"][UNPLACED]
        assert area["name"] == UNPLACED_LABEL
        assert area["unplaced"] is True and "pop" not in area
        month = area["months"]["2026-05"]
        assert month["events"] == {"outage": 1} and "pop" not in month

    def test_an_open_case_names_its_area_instead_of_being_listed_twice(self):
        """The county's list is the only copy; the front end groups it by area."""
        county = build_site([_open()], NOW, TOWNS)["counties"]["Carlow"]
        assert [(o["title"], o["area"]) for o in county["open"]] == [
            ("Burst Water Main - Carlow", "T1")
        ]
        assert "open" not in county["towns"]["T1"]


class TestPayload:
    """The area breakdown is the bulk of the page, so anything zero, absent or
    implied is left out and the reader fills it in."""

    def test_zero_severities_are_dropped_from_an_area_month(self):
        month = build_site([_case()], NOW, TOWNS)["counties"]["Carlow"]
        assert month["towns"]["T1"]["months"]["2026-05"]["events"] == {"outage": 1}
        # the county keeps every severity: its row always renders all four
        assert set(month["months"]["2026-05"]["events"]) == {
            "outage",
            "quality",
            "degraded",
            "maintenance",
        }

    def test_an_area_month_carries_no_estimate(self):
        month = build_site([_case()], NOW, TOWNS)["counties"]["Carlow"]
        assert not {"person_h", "availability"} & set(month["towns"]["T1"]["months"]["2026-05"])

    def test_an_open_entry_names_its_area(self):
        county = build_site([_open()], NOW, TOWNS)["counties"]["Carlow"]
        assert set(county["open"][0]) == {"sev", "title", "loc", "since", "area", "name", "ref"}
        assert (county["open"][0]["area"], county["open"][0]["name"]) == ("T1", "Testtown")

    def test_a_month_with_nothing_resolved_omits_the_count(self):
        month = build_site([_scheduled()], NOW, TOWNS)["counties"]["Carlow"]
        assert "resolved_n" not in month["towns"]["T1"]["months"]["2026-05"]


class TestVanished:
    """An Open case the feed no longer serves is not open: nothing will ever
    close it otherwise, and the open list would carry it for good."""

    def _row(self, **overrides):
        base = dict(
            status="Open",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            vanished_at="2026-05-05T12:00:00+00:00",
        )
        return _case(**(base | overrides))

    def test_it_is_neither_open_nor_resolved(self):
        county = build_site([self._row()], NOW, TOWNS)["counties"]["Carlow"]
        assert county["open"] == [] and county["open_total"] == 0
        assert county["resolved"] == {}

    def test_it_stops_accruing_to_now(self):
        # no end signal and no lift: the closed-no-signal branch, not the accrual
        live = resolve_case(self._row(vanished_at=None), {}, NOW)
        gone = resolve_case(self._row(), {}, NOW)
        assert live.intervals[0][1] == NOW
        assert gone.intervals[0][1] == live.start + timedelta(seconds=1)
        assert not gone.is_open

    def test_a_vanished_boil_notice_is_closed_with_no_signal(self):
        row = self._row(work_category="boil_notice_issued", title="Boil Water Notice - Carlow")
        assert boil_notice_fate(row, {}, NOW)[0] == "closed_no_signal"


class TestOpenReading:
    """A case is open only while nothing the notice itself said has ended it.

    The feed's `status` lags a stated completion by a median of three days
    (2026-09-05, notes/statuspage-methodology.md), and the accrual already
    stops charging at the extracted end. Before this the badge read `status`
    alone, so CAR00119809 sat under "Open now" beneath its own "works are now
    complete" update. Every surface that says open reads Case.is_open, so the
    county list is checked alongside the history and the feed here.
    """

    # CAR00119809's shape: published 08:40, complete at 14:36 the same day,
    # still 'Open' in the feed two days later
    def _complete(self, **overrides):
        base = dict(
            status="Open",
            start_date="2026-05-08T08:40:00+00:00",
            notice_to_end_seconds=17747.0,
            end_source="completion_update",
            end_local_date="2026-05-08",
            end_local_time="14:36",
        )
        return _case(**(base | overrides))

    def test_a_reported_completion_closes_it_everywhere(self, tmp_path):
        site = build_site([self._complete(description="Works are now complete.")], NOW, TOWNS)
        county = site["counties"]["Carlow"]
        assert county["open"] == [] and county["open_total"] == 0
        event = site["history"]["Carlow"]["T1"]["events"][0]
        assert "open" not in event and event["confirmed"] == 1
        assert event["closed"] == "2026-05-08"  # its own completion, not the feed's
        site.pop("recurrence_report")
        write_site(site, tmp_path, TOWNS)
        page = (tmp_path / "c" / "carlow.html").read_text()
        assert '<section id="open">' not in page
        assert "Works are now complete" not in page
        feed = (tmp_path / "feed" / "carlow.xml").read_text()
        assert "still open" not in feed and "closed 2026-05-08</summary>" in feed

    def test_the_reading_changes_what_is_said_and_nothing_that_is_charged(self):
        """The arithmetic trusted the extracted end already; this only brings
        the display into line with it. Same case, feed Open and feed Closed:
        identical figures, differing only in the open list."""
        as_open = build_site([self._complete()], NOW, TOWNS)["counties"]["Carlow"]
        as_closed = build_site([self._complete(status="Closed")], NOW, TOWNS)
        as_closed = as_closed["counties"]["Carlow"]
        assert as_open == as_closed
        assert as_open["months"]["2026-05"]["median_completion_h"] == round(17747 / 3600, 1)

    def test_a_completion_still_ahead_of_the_build_leaves_it_open(self):
        """An update written for a time still to come: nothing has ended yet."""
        row = self._complete(end_local_date="2026-05-10", end_local_time="09:00")  # NOW is 00:00
        assert is_open(row, NOW)
        county = build_site([row], NOW, TOWNS)["counties"]["Carlow"]
        assert county["open_total"] == 1

    def test_a_passed_scheduled_end_does_not_close_it(self):
        """A schedule is a plan the works may have overrun, the same line the
        published median draws. 133 of the 562 open cases on 2026-09-05 were
        past one; they stay open until the feed or their own text says otherwise."""
        row = self._complete(end_source="scheduled_end_with_time")
        assert is_open(row, NOW)
        for source in ("not_found", None):
            assert is_open(_open(end_source=source), NOW)

    def test_a_completion_before_publication_closes_it(self):
        """The negative-span family: build.py nulls the span, the end stands."""
        row = self._complete(notice_to_end_seconds=None, end_local_date="2026-05-06")
        assert not is_open(row, NOW)

    def test_a_lift_with_immediate_effect_is_not_open(self):
        row = self._complete(
            work_category="boil_notice_lifted",
            end_source="lifted_immediate",
            notice_to_end_seconds=None,
            end_local_date=None,
            end_local_time=None,
        )
        assert not is_open(row, NOW)

    def _standing(self, cat="consumption_notice_issued", **overrides):
        base = dict(
            work_category=cat,
            status="Open",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            end_local_time=None,
            location="Downings",
            reference_num="ISS1",
        )
        return _case(**(base | overrides))

    def _lift(self, cat, start_date):
        return _case(
            id=99,
            work_category=cat,
            status="Closed",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            location="Downings",
            reference_num="LIFT1",
            start_date=start_date,
        )

    @pytest.mark.parametrize(
        "issued, lifted",
        [
            ("boil_notice_issued", "boil_notice_lifted"),
            ("consumption_notice_issued", "consumption_notice_lifted"),
        ],
    )
    def test_a_paired_lift_closes_the_notice(self, issued, lifted):
        rows = [self._standing(issued), self._lift(lifted, "2026-05-03T00:00:00+00:00")]
        county = build_site(rows, NOW, TOWNS)["counties"]["Carlow"]
        assert county["open"] == [] and county["open_total"] == 0
        assert county["months"]["2026-05"]["health_n"] == 1

    def test_a_lift_stamped_before_its_issue_still_leaves_the_notice_counted(self):
        # Downings, 232476: the lift is stamped a day before the issue it lifts
        rows = [
            self._standing("boil_notice_issued", start_date="2026-05-02T11:18:49+00:00"),
            self._lift("boil_notice_lifted", "2026-05-01T08:18:20+00:00"),
        ]
        county = build_site(rows, NOW, TOWNS)["counties"]["Carlow"]
        assert county["open"] == []
        month = county["months"]["2026-05"]
        assert month["events"]["quality"] == 1 and month["health_n"] == 1

    def test_an_unlifted_do_not_consume_notice_closes_at_the_cap(self):
        """Marker and open status stop together (owner decision, 2026-09-24)."""
        young = self._standing(start_date="2026-05-01T00:00:00+00:00")
        now = datetime(2026, 5, 10, tzinfo=UTC)
        county = build_site([young], now, TOWNS)["counties"]["Carlow"]
        assert county["open_total"] == 1 and county["months"]["2026-05"]["health_now"] == 1
        now = datetime(2026, 5, 20, tzinfo=UTC)
        county = build_site([young], now, TOWNS)["counties"]["Carlow"]
        assert county["open_total"] == 0 and county["months"]["2026-05"]["health_now"] == 0
        assert county["months"]["2026-05"]["events"]["quality"] == 1

    def test_the_cap_closes_a_standing_notice_whatever_end_it_reported(self):
        row = self._standing(
            end_source="scheduled_end_with_time",
            end_local_date="2026-05-03",
            end_local_time="12:00",
            notice_to_end_seconds=2.5 * 86400,
        )
        now = datetime(2026, 5, 20, tzinfo=UTC)
        assert is_open(row, now)
        county = build_site([row], now, TOWNS)["counties"]["Carlow"]
        assert county["open_total"] == 0

    def test_the_feed_and_the_vanished_stamp_still_close_it_first(self):
        assert not is_open(_open(status="Closed"), NOW)
        assert not is_open(_open(vanished_at="2026-05-05T12:00:00+00:00"), NOW)


class TestResolved:
    """A case's close date is its own reported completion where it has one, else
    cases.closed_at - see closed_on and notes/statuspage-methodology.md."""

    def test_a_reported_completion_dates_the_close(self):
        # the feed closed it four days after the notice said the works were done
        rows = [_case(status="Closed", closed_at="2026-05-06T04:00:00+00:00")]
        county = build_site(rows, NOW, TOWNS)["counties"]["Carlow"]
        assert county["resolved"]["2026-05"]["cases"][0]["closed"] == "2026-05-02"

    def test_a_completion_the_feed_has_not_closed_yet_is_listed(self):
        rows = [_case(status="Open", closed_at=None)]
        county = build_site(rows, NOW, TOWNS)["counties"]["Carlow"]
        assert county["open_total"] == 0
        assert county["resolved"]["2026-05"]["n"] == 1

    def test_a_completion_the_feed_closed_next_month_is_filed_under_its_own(self):
        rows = [
            _case(
                status="Closed",
                start_date="2026-04-30T09:00:00+00:00",
                end_local_date="2026-04-30",
                end_local_time="17:00",
                notice_to_end_seconds=7 * 3600.0,
                closed_at="2026-05-03T04:00:00+00:00",
            )
        ]
        county = build_site(rows, NOW, TOWNS)["counties"]["Carlow"]
        assert set(county["resolved"]) == {"2026-04"}

    def test_an_event_with_a_pin_still_open_is_not_listed_closed(self):
        rows = [_open(id=1), _case(id=2, status="Open", full_lat=52.837)]
        site = build_site(rows, NOW, TOWNS)
        county = site["counties"]["Carlow"]
        assert county["open_total"] == 1 and county["resolved"] == {}
        assert "closed" not in site["history"]["Carlow"]["T1"]["events"][0]

    def test_an_event_closes_on_its_earliest_pin(self):
        rows = [
            _scheduled(id=10, status="Closed", closed_at="2026-05-06T04:00:00+00:00"),
            _case(id=11, status="Closed", full_lat=52.837),
        ]
        site = build_site(rows, NOW, TOWNS)
        assert site["counties"]["Carlow"]["resolved"]["2026-05"]["cases"][0]["closed"] == (
            "2026-05-02"
        )
        assert site["history"]["Carlow"]["T1"]["events"][0]["closed"] == "2026-05-02"

    def test_a_paired_lift_dates_the_close(self):
        issue = _case(
            work_category="consumption_notice_issued",
            status="Open",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            end_local_time=None,
            location="Downings",
            reference_num="ISS1",
        )
        lift = _case(
            id=99,
            work_category="consumption_notice_lifted",
            status="Closed",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            location="Downings",
            reference_num="LIFT1",
            start_date="2026-05-03T10:00:00+00:00",
        )
        county = build_site([issue, lift], NOW, TOWNS)["counties"]["Carlow"]
        assert county["resolved"]["2026-05"]["cases"][0]["closed"] == "2026-05-03"

    def test_the_cap_dates_the_close_of_a_standing_notice(self):
        row = _case(
            work_category="consumption_notice_issued",
            status="Open",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            end_local_time=None,
        )
        now = datetime(2026, 5, 20, tzinfo=UTC)
        county = build_site([row], now, TOWNS)["counties"]["Carlow"]
        assert county["resolved"]["2026-05"]["cases"][0]["closed"] == "2026-05-15"

    def test_a_completion_before_a_start_is_compared_as_instants(self):
        # 00:10 Irish time on 1 June is 23:10 UTC on 31 May, before a 23:30 start
        row = _case(
            status="Closed",
            start_date="2026-05-31T23:30:00+00:00",
            notice_to_end_seconds=None,
            end_local_date="2026-06-01",
            end_local_time="00:10",
            closed_at="2026-06-02T04:00:00+00:00",
        )
        county = build_site([row], datetime(2026, 6, 10, tzinfo=UTC), TOWNS)
        assert county["counties"]["Carlow"]["resolved"]["2026-06"]["cases"][0]["closed"] == (
            "2026-06-02"
        )

    def test_a_completion_before_a_restamped_start_falls_back_to_closed_at(self):
        """The history reads a close before the start as a withdrawal."""
        rows = [
            _case(
                status="Closed",
                start_date="2026-05-04T09:00:00+00:00",
                notice_to_end_seconds=None,
                end_local_date="2026-05-02",
                closed_at="2026-05-06T04:00:00+00:00",
            )
        ]
        county = build_site(rows, NOW, TOWNS)["counties"]["Carlow"]
        assert county["resolved"]["2026-05"]["cases"][0]["closed"] == "2026-05-06"

    def test_a_closed_case_is_listed_under_the_month_it_was_observed_to_close(self):
        rows = [_scheduled(status="Closed", closed_at="2026-05-06T04:00:00+00:00")]
        county = build_site(rows, NOW, TOWNS)["counties"]["Carlow"]
        assert county["resolved"]["2026-05"]["n"] == 1
        assert county["resolved"]["2026-05"]["cases"][0]["closed"] == "2026-05-06"
        assert county["towns"]["T1"]["months"]["2026-05"]["resolved_n"] == 1

    def test_a_case_that_closed_before_the_column_existed_is_not_counted(self):
        """NULL closed_at is ambiguous, so it is reported as nothing rather than
        guessed at."""
        rows = [_scheduled(status="Closed", closed_at=None)]
        assert build_site(rows, NOW, TOWNS)["counties"]["Carlow"]["resolved"] == {}

    def test_an_open_case_is_never_listed_as_resolved(self):
        rows = [_open(closed_at="2026-05-06T04:00:00+00:00")]
        county = build_site(rows, NOW, TOWNS)["counties"]["Carlow"]
        assert county["resolved"] == {}
        assert county["open_total"] == 1

    def test_a_multi_pin_event_resolves_once(self):
        rows = [
            _case(id=1, status="Closed", closed_at="2026-05-06T04:00:00+00:00"),
            _case(id=2, status="Closed", closed_at="2026-05-06T04:00:00+00:00"),
        ]
        county = build_site(rows, NOW, TOWNS)["counties"]["Carlow"]
        assert county["resolved"]["2026-05"]["n"] == 1

    def test_the_listed_cases_are_capped_but_the_count_is_not(self):
        rows = [
            _scheduled(
                id=i,
                reference_num=f"CAR{i}",
                status="Closed",
                closed_at=f"2026-05-{i + 1:02d}T04:00:00+00:00",
            )
            for i in range(25)
        ]
        resolved = build_site(rows, NOW, TOWNS)["counties"]["Carlow"]["resolved"]
        assert resolved["2026-05"]["n"] == 25
        assert len(resolved["2026-05"]["cases"]) == 20
        # newest first, so the cap drops the oldest
        assert resolved["2026-05"]["cases"][0]["closed"] == "2026-05-25"


# May is in progress under NOW, and the top ten is a finished-month list, so
# these need a clock that has left May behind
AFTER_MAY = datetime(2026, 6, 15, tzinfo=UTC)


# the committed mains table, which the count divides by
MAINS_KM = county_mains_km(read_zones())
OCTOBER = datetime(2026, 10, 6, tzinfo=UTC)


def _notices(county, prefix, per_month, **overrides):
    """One closed burst main per notice, `per_month` of them in May to September."""
    rows = []
    for month, count in zip(range(5, 10), per_month):
        for i in range(count):
            ref = f"{prefix}{len(rows) + 1:08d}"
            rows.append(
                _case(
                    id=len(rows) + 1,
                    county=county,
                    reference_num=ref,
                    start_date=f"2026-{month:02d}-{1 + i % 28:02d}T09:00:00+00:00",
                    end_local_date=f"2026-{month:02d}-{1 + i % 28:02d}",
                    end_local_time="15:00",
                    notice_to_end_seconds=6 * 3600,
                    **overrides,
                )
            )
    return rows


def _supply(site, county, key):
    return [site["counties"][county]["months"][f"2026-{m:02d}"][key] for m in range(5, 10)]


class TestSupplyNotices:
    """The count the methodology note measured on release 2026-11-22-2154: every event
    that is not a quality notice, planned works included. The rows here are
    Kerry's and Carlow's May to September, one event each."""

    KERRY = (158, 154, 312, 173, 166)
    KERRY_PLANNED = (32, 37, 22, 22, 35)
    CARLOW = (4, 19, 8, 15, 21)
    CARLOW_PLANNED = (2, 14, 1, 5, 10)

    def _site(self, extra=()):
        rows = []
        for county, prefix, total, planned in (
            ("Kerry", "KER", self.KERRY, self.KERRY_PLANNED),
            ("Carlow", "CAR", self.CARLOW, self.CARLOW_PLANNED),
        ):
            rows += _notices(county, prefix, [t - p for t, p in zip(total, planned)])
            rows += _notices(
                county, prefix + "P", planned, work_category="essential_works", work_type="Planned"
            )
        rows += list(extra)
        return build_site([dict(r, id=i + 1) for i, r in enumerate(rows)], OCTOBER, TOWNS)

    def test_kerry_and_carlow_reproduce_the_plan(self):
        site = self._site()
        assert _supply(site, "Kerry", "supply_per_100km")[2] == 11.46
        assert _supply(site, "Carlow", "supply_per_100km") == [0.68, 3.25, 1.37, 2.56, 3.59]
        assert "".join(_supply(site, "Kerry", "supply_grade")) == "DDFEE"
        assert "".join(_supply(site, "Carlow", "supply_grade")) == "ACABC"

    def test_planned_works_count_and_are_told_apart(self):
        july = self._site()["counties"]["Kerry"]["months"]["2026-07"]
        assert (july["supply_notices"], july["planned"]) == (312, 22)

    def test_the_outage_count_sits_beside_it(self):
        july = self._site()["counties"]["Kerry"]["months"]["2026-07"]
        assert july["outage_notices"] == 312 - 22

    def test_every_class_but_quality_counts(self):
        extra = [
            _case(
                county="Carlow",
                reference_num="CAR00000101",
                work_category="mains_repair",
                work_type="Planned",
            ),
            _case(county="Carlow", reference_num="CAR00000102", work_category="discolouration"),
            _case(county="Carlow", reference_num="CAR00000103", work_category="water_conservation"),
            _case(
                county="Carlow",
                reference_num="CAR00000104",
                work_category="boil_notice_lifted",
                end_source="lifted_immediate",
            ),
            _case(
                county="Carlow",
                reference_num="CAR00000105",
                work_category="reservoir_interruption",
                description="Supply will be shut off nightly from 10pm until 7am.",
            ),
            _case(county="Carlow", reference_num="HM0000000106", work_category="investigation"),
        ]
        may = self._site(extra)["counties"]["Carlow"]["months"]["2026-05"]
        assert (may["supply_notices"], may["planned"]) == (4 + 4, 2 + 1)

    def test_an_event_is_planned_only_when_every_pin_is(self):
        pins = [
            _case(
                county="Carlow",
                reference_num="CAR00000201",
                work_category="essential_works",
                work_type=work_type,
            )
            for work_type in ("Planned", "Unplanned")
        ]
        may = self._site(pins)["counties"]["Carlow"]["months"]["2026-05"]
        assert (may["supply_notices"], may["planned"]) == (4 + 1, 2)

    def test_the_cuts_are_two_three_four_six_and_eight(self):
        assert SUPPLY_CUTS == (2.0, 3.0, 4.0, 6.0, 8.0)
        for above, below, cut in zip("ABCDE", "BCDEF", SUPPLY_CUTS):
            assert count_grade(cut - 0.01) == above
            assert count_grade(cut) == below

    def test_a_month_seen_only_in_part_carries_its_count_and_no_letter(self):
        site = self._site()
        october = site["counties"]["Kerry"]["months"]["2026-10"]
        assert (october["supply_per_100km"], october["supply_grade"]) == (None, None)
        assert site["national"]["2026-04"]["supply_per_100km"] is None

    def test_the_last_30_days_and_the_nation_carry_it_and_the_nation_no_letter(self):
        site = self._site()
        last_30 = site["counties"]["Kerry"]["last_30"]
        assert last_30["supply_grade"] == count_grade(last_30["supply_per_100km"])
        assert site["last_30"]["supply_notices"] == sum(
            c["last_30"]["supply_notices"] for c in site["counties"].values()
        )
        assert site["national"]["2026-07"]["supply_notices"] == 312 + 8
        assert "supply_grade" not in site["last_30"]
        assert "supply_grade" not in site["national"]["2026-07"]


def _per_100km(site, county):
    return _supply(site, county, "supply_per_100km")


class TestNoticesPer100km:
    """The gate, the window and the outage count beside the letter's. The rows
    are release 2026-10-06-2104's 648 Kerry and 26 Carlow outage notices over
    May to September, one event each; an outage notice is a supply notice, so
    the two counts agree here and TestSupplyNotices tells them apart."""

    KERRY = (99, 100, 196, 130, 123)
    CARLOW = (1, 4, 3, 7, 11)

    def _site(self, extra=()):
        rows = _notices("Kerry", "KER", self.KERRY) + _notices("Carlow", "CAR", self.CARLOW)
        rows += [dict(r, id=len(rows) + i + 1) for i, r in enumerate(extra)]
        return build_site(rows, OCTOBER, TOWNS)

    def test_kerry_and_carlow_reproduce_the_note(self):
        site = self._site()
        assert round(sum(_per_100km(site, "Kerry")), 1) == 23.8
        assert round(sum(_per_100km(site, "Carlow")), 1) == 4.4
        assert site["counties"]["Kerry"]["mains_km"] == 2723
        assert site["national"]["2026-07"]["supply_notices"] == 196 + 3

    def test_a_month_counts_what_was_published_in_it(self):
        kerry = self._site()["counties"]["Kerry"]["months"]["2026-07"]
        assert kerry["outage_notices"] == 196
        assert kerry["supply_per_100km"] == round(100 * 196 / MAINS_KM["Kerry"], 2)
        assert kerry["supply_grade"] == count_grade(kerry["supply_per_100km"]) == "E"

    def test_an_event_counts_once_and_in_the_month_of_its_earliest_pin(self):
        twin = _case(
            county="Kerry",
            reference_num="KER00000001",
            start_date="2026-06-01T09:00:00+00:00",
            end_local_date="2026-06-01",
        )
        site = self._site([twin])
        assert site["counties"]["Kerry"]["months"]["2026-05"]["outage_notices"] == 99
        assert site["counties"]["Kerry"]["months"]["2026-06"]["outage_notices"] == 100

    def test_only_outage_events_count(self):
        not_outages = [
            _case(
                county="Carlow",
                reference_num="CAR00000101",
                work_category="mains_repair",
                work_type="Planned",
            ),
            _case(county="Carlow", reference_num="CAR00000102", work_category="discolouration"),
            _case(county="Carlow", reference_num="CAR00000103", work_category="water_conservation"),
            _case(
                county="Carlow",
                reference_num="CAR00000104",
                work_category="boil_notice_lifted",
                end_source="lifted_immediate",
            ),
            _case(
                county="Carlow",
                reference_num="CAR00000105",
                work_category="reservoir_interruption",
                description="Supply will be shut off nightly from 10pm until 7am.",
            ),
        ]
        site = self._site(not_outages)
        assert site["counties"]["Carlow"]["months"]["2026-05"]["outage_notices"] == 1

    def test_a_notice_dated_ahead_of_the_build_waits_for_its_day(self):
        ahead = _open(
            county="Carlow", reference_num="CAR00000106", start_date="2026-10-20T09:00:00+00:00"
        )
        site = self._site([ahead])
        assert site["counties"]["Carlow"]["months"]["2026-10"]["outage_notices"] == 0

    def test_a_notice_from_before_collection_began_is_not_counted(self):
        early = _case(
            county="Carlow",
            reference_num="CAR00000107",
            start_date="2026-04-10T09:00:00+00:00",
            end_local_date="2026-04-10",
        )
        site = self._site([early])
        assert site["counties"]["Carlow"]["months"]["2026-04"]["outage_notices"] == 0

    def test_the_month_in_progress_carries_its_count_and_no_letter(self):
        fresh = _case(
            county="Kerry",
            reference_num="KER00000900",
            start_date="2026-10-01T09:00:00+00:00",
            end_local_date="2026-10-01",
        )
        month = self._site([fresh])["counties"]["Kerry"]["months"]["2026-10"]
        figures = (month["supply_notices"], month["supply_per_100km"], month["supply_grade"])
        assert figures == (1, None, None)

    def test_a_month_seen_only_in_part_gets_no_letter(self):
        april = self._site()["counties"]["Carlow"]["months"]["2026-04"]
        assert (april["supply_per_100km"], april["supply_grade"]) == (None, None)
        assert self._site()["national"]["2026-04"]["supply_per_100km"] is None

    def test_the_last_30_days_span_the_month_boundary(self):
        # OCTOBER is the 6th: the window opens on 6 September
        before = _case(
            county="Carlow",
            reference_num="CAR00000901",
            start_date="2026-09-05T09:00:00+00:00",
            end_local_date="2026-09-05",
        )
        inside = _case(
            county="Carlow",
            reference_num="CAR00000902",
            start_date="2026-09-07T09:00:00+00:00",
            end_local_date="2026-09-07",
        )
        today = _case(
            county="Carlow",
            reference_num="CAR00000903",
            start_date="2026-10-02T09:00:00+00:00",
            end_local_date="2026-10-02",
        )
        base = self._site()["counties"]["Carlow"]["last_30"]["supply_notices"]
        site = self._site([before, inside, today])
        last_30 = site["counties"]["Carlow"]["last_30"]
        assert last_30["supply_notices"] == base + 2
        km = MAINS_KM["Carlow"]
        assert last_30["supply_per_100km"] == round(100 * last_30["supply_notices"] / km, 2)
        assert last_30["supply_grade"] == count_grade(last_30["supply_per_100km"])
        assert site["last_30"]["supply_notices"] == sum(
            c["last_30"]["supply_notices"] for c in site["counties"].values()
        )
        assert "supply_grade" not in site["last_30"]

    def test_one_notice_on_the_first_of_the_month_does_not_set_the_letter(self):
        first = datetime(2026, 11, 1, 6, tzinfo=timezone.utc)
        fresh = _case(
            county="Carlow",
            reference_num="CAR00000904",
            start_date="2026-11-01T02:00:00+00:00",
            end_local_date="2026-11-01",
        )
        rows = _notices("Carlow", "CAR", self.CARLOW) + [dict(fresh, id=999)]
        carlow = build_site(rows, first, TOWNS)["counties"]["Carlow"]
        assert carlow["months"]["2026-11"]["supply_grade"] is None
        assert carlow["last_30"]["supply_grade"] == "A"

    def test_a_window_seen_only_in_part_gets_no_letter(self):
        # the fixture's one May notice is in both windows; the one before
        # collection began is inside the part window and must not be counted
        early = _case(
            county="Carlow",
            reference_num="CAR00000905",
            start_date="2026-04-19T12:00:00+00:00",
            end_local_date="2026-04-19",
        )
        rows = _notices("Carlow", "CAR", self.CARLOW) + [dict(early, id=999)]
        for now, lettered in (
            (COLLECTION_START + timedelta(days=29), False),
            (COLLECTION_START + timedelta(days=30), True),
        ):
            site = build_site(rows, now, TOWNS)
            last_30 = site["counties"]["Carlow"]["last_30"]
            assert last_30["supply_notices"] == 1
            assert (last_30["supply_grade"] is not None) is lettered
            assert (site["last_30"]["supply_per_100km"] is not None) is lettered

    def test_a_month_is_lettered_from_the_instant_it_ends(self):
        rows = _notices("Carlow", "CAR", self.CARLOW)
        end = datetime(2026, 9, 30, 23, tzinfo=timezone.utc)  # Dublin midnight
        for now, lettered in ((end - timedelta(seconds=1), False), (end, True)):
            sep = build_site(rows, now, TOWNS)["counties"]["Carlow"]["months"]["2026-09"]
            assert (sep["supply_grade"] is not None) is lettered

    def test_a_stale_release_counts_only_to_its_last_read(self):
        rows = _notices("Carlow", "CAR", self.CARLOW)
        last_read = datetime(2026, 9, 29, 7, tzinfo=timezone.utc)
        stale = build_site(rows, OCTOBER, TOWNS, data_as_of=last_read)
        fresh = build_site(rows, last_read, TOWNS)
        assert stale["counties"]["Carlow"]["months"]["2026-09"]["supply_grade"] is None
        assert stale["counties"]["Carlow"]["last_30"] == fresh["counties"]["Carlow"]["last_30"]
        assert stale["last_30"] == fresh["last_30"]

    def test_a_rate_rounding_onto_a_cut_takes_the_letter_it_shows(self):
        rows = _notices("Carlow", "CAR", self.CARLOW)
        mains = dict(MAINS_KM, Carlow=100 / 1.996)
        may = build_site(rows, OCTOBER, TOWNS, mains_km=mains)["counties"]["Carlow"]
        month = may["months"]["2026-05"]
        assert (month["supply_per_100km"], month["supply_grade"]) == (2.0, "B")

    def test_a_quiet_month_is_an_a(self):
        lo, hi = month_bounds("2026-05")
        assert supply_figures([], MAINS_KM["Carlow"], lo, hi, hi) == {
            "supply_notices": 0,
            "planned": 0,
            "supply_per_100km": 0.0,
            "supply_grade": "A",
        }

    def test_the_national_rate_is_over_every_county_main(self):
        national = self._site()["national"]["2026-05"]
        assert national["supply_notices"] == 100
        assert national["supply_per_100km"] == round(100 * 100 / sum(MAINS_KM.values()), 2)


class TestClearDays:
    """ "N/M clear days" is the one figure on the site that could overstate.

    Counting every day of the month whose severity is empty counts days that
    have not happened yet as clear — on 6 August a county with four bad days out
    of six read "27/31 clear days", which is both wrong and flattering.
    """

    def _month(self, now, month_key="2026-05"):
        return build_site([_case(start_date=MAY_1)], now, TOWNS)["counties"]["Carlow"]["months"][
            month_key
        ]

    def test_the_in_progress_month_counts_only_days_that_have_happened(self):
        month = self._month(NOW)  # 10 May 2026
        assert month["days_elapsed"] == 10
        assert len(month["days"]) == 31  # the bar still draws the whole month
        # the one case runs on 1 May, so nine of the ten elapsed days are clear
        assert month["clear_days"] == 9

    def test_a_finished_month_counts_every_day(self):
        month = self._month(AFTER_MAY)
        assert month["days_elapsed"] == 31
        assert month["clear_days"] == 30

    def test_days_before_collection_began_are_not_counted_as_clear(self):
        # April 2026 is a part-month: collection started on the 20th, so the
        # first 19 days are "nd" and belong to neither figure
        month = self._month(AFTER_MAY, "2026-04")
        assert month["days_elapsed"] == 11
        assert month["clear_days"] == 11

    def test_clear_days_never_exceeds_days_elapsed(self):
        for now in (NOW, AFTER_MAY):
            for month_key, month in build_site([_case()], now, TOWNS)["counties"]["Carlow"][
                "months"
            ].items():
                assert month["clear_days"] <= month["days_elapsed"], month_key


class TestQualityDaysDoNotColourTheBars:
    """Quality notices left the day bars in the 2026-08-26 design alignment:
    the healthmark and the county pages carry drinking-water notices, and the
    bar shows availability alone."""

    def test_a_quality_only_day_renders_clear(self):
        month = build_site([_case(work_category="boil_notice_issued")], NOW, TOWNS)["counties"][
            "Carlow"
        ]["months"]["2026-05"]
        assert month["days"][0] == [""]
        assert month["clear_days"] == 10  # the notice day included
        assert month["events"]["quality"] == 1  # still counted, just not painted

    def test_a_quality_and_restriction_day_shows_the_restriction(self):
        # worst-severity short-circuits, so this only works with quality skipped
        # server-side; a client-side remap of ["quality", pct] could not recover
        # the restriction underneath
        rows = [
            _case(id=1, work_category="boil_notice_issued"),
            _case(
                id=2,
                reference_num="CAR00000002",
                work_category=None,
                work_type=None,
                reduced_pressure=1,
            ),
        ]
        month = build_site(rows, NOW, TOWNS)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["days"][0][0] == "degraded"


class TestTopEvents:
    """The longest disruptions nationally: the month's outage notices whose end
    was observed, by the hours the published median reads."""

    def test_events_rank_by_hours_to_works_complete_across_counties(self):
        rows = [
            _case(id=1, reference_num="CAR1"),
            _case(
                id=2,
                reference_num="KIL1",
                county="Kildare",
                notice_to_end_seconds=48 * 3600,
                end_local_date="2026-05-03",
            ),
        ]
        top = build_site(rows, AFTER_MAY, TOWNS)["top"]["2026-05"]
        assert [r["county"] for r in top] == ["Kildare", "Carlow"]
        assert [r["hours"] for r in top] == [48.0, 24.0]
        assert not {"person_h", "people"} & set(top[0])

    def test_only_an_observed_completion_is_ranked(self):
        """A schedule is a plan and a token is no measurement: the same line the
        median draws."""
        rows = [
            _case(id=1, reference_num="CAR1"),
            _case(
                id=2,
                reference_num="CAR2",
                end_source="scheduled_end_with_time",
                notice_to_end_seconds=200 * 3600,
                end_local_date="2026-05-09",
            ),
            _case(
                id=3,
                reference_num="CAR3",
                notice_to_end_seconds=None,
                end_source="not_found",
                end_local_date=None,
            ),
        ]
        site = build_site(rows, AFTER_MAY, TOWNS)
        assert [r["ref"] for r in site["top"]["2026-05"]] == ["CAR1"]
        month = site["national"]["2026-05"]
        assert (month["completed_n"], month["scheduled_n"], month["no_end_n"]) == (1, 1, 1)

    def test_a_pin_cut_at_the_cap_flags_the_row_whatever_its_end_signal(self):
        rows = [_case(notice_to_end_seconds=20 * 86400, end_local_date="2026-05-21")]
        [row] = build_site(rows, AFTER_MAY, TOWNS)["top"]["2026-05"]
        assert (row["hours"], row["capped"]) == (CAP_DAYS * 24.0, 1)
        scheduled = _case(
            id=2,
            end_source="scheduled_end_with_time",
            notice_to_end_seconds=20 * 86400,
            end_local_date="2026-05-21",
        )
        [row] = build_site([_case(), scheduled], AFTER_MAY, TOWNS)["top"]["2026-05"]
        assert (row["hours"], row["capped"]) == (CAP_DAYS * 24.0, 1)
        open_pin = _open(id=2, start_date="2026-05-01T00:00:00+00:00")
        [row] = build_site([_case(), open_pin], AFTER_MAY, TOWNS)["top"]["2026-05"]
        assert (row["hours"], row["capped"]) == (CAP_DAYS * 24.0, 1)
        assert "capped" not in build_site([_case()], AFTER_MAY, TOWNS)["top"]["2026-05"][0]

    def test_pins_adding_up_past_the_cap_are_not_flagged(self):
        rows = [
            _case(id=1, notice_to_end_seconds=200 * 3600.0, end_local_date="2026-05-09"),
            _case(
                id=2,
                start_date="2026-05-11T00:00:00+00:00",
                notice_to_end_seconds=200 * 3600.0,
                end_local_date="2026-05-19",
            ),
        ]
        [row] = build_site(rows, AFTER_MAY, TOWNS)["top"]["2026-05"]
        assert row["hours"] == 400.0 and "capped" not in row

    def test_a_tie_goes_to_the_earlier_publication(self):
        rows = [
            _case(
                id=1,
                reference_num="CAR1",
                start_date="2026-05-03T00:00:00+00:00",
                end_local_date="2026-05-04",
            ),
            _case(id=2, reference_num="CAR2"),
        ]
        top = build_site(rows, AFTER_MAY, TOWNS)["top"]["2026-05"]
        assert [r["ref"] for r in top] == ["CAR2", "CAR1"]

    def test_the_in_progress_month_is_excluded(self):
        # the whole scope decision: an open event accruing toward the 14-day cap
        # would reshuffle the list between builds
        rows = [_case()]
        assert "2026-05" not in build_site(rows, NOW, TOWNS)["top"]
        assert "2026-05" in build_site(rows, AFTER_MAY, TOWNS)["top"]

    def test_the_list_is_capped_at_ten(self):
        rows = [
            _case(
                id=i,
                reference_num=f"CAR{i}",
                notice_to_end_seconds=(i + 1) * 3600,
                end_local_date="2026-05-03",
            )
            for i in range(15)
        ]
        top = build_site(rows, AFTER_MAY, TOWNS)["top"]["2026-05"]
        assert len(top) == 10
        # largest first, so the cap drops the shortest five
        assert top[0]["hours"] == 15.0
        assert top[-1]["hours"] == 6.0

    def test_only_supply_disruptions_are_ranked(self):
        # pins the classification fix to the page: a restriction notice ran at #9
        # nationally in July 2026 purely because its title spelling was missing
        # from the rule table
        rows = [
            _case(
                id=1,
                reference_num="CAR1",
                work_category="water_conservation",
                notice_to_end_seconds=200 * 3600,
                end_local_date="2026-05-09",
            ),
            _case(
                id=2,
                reference_num="CAR2",
                work_category="leak_detection",
                notice_to_end_seconds=200 * 3600,
                end_local_date="2026-05-09",
            ),
            _case(id=3, reference_num="CAR3"),
        ]
        top = build_site(rows, AFTER_MAY, TOWNS)["top"]["2026-05"]
        assert [r["ref"] for r in top] == ["CAR3"]

    def test_a_multi_pin_event_is_one_row(self):
        rows = [_case(id=1), _case(id=2, full_lat=52.837)]
        top = build_site(rows, AFTER_MAY, TOWNS)["top"]["2026-05"]
        assert len(top) == 1
        assert top[0]["pins"] == 2

    def test_the_badge_counts_pins_not_events(self):
        """Region.observed_end is OR'd across an event's pins, so it would call
        this an observed completion; 3 of its 4 notices only stated a plan."""
        rows = [_case(id=1)] + [
            _case(id=i, end_source="scheduled_end_with_time") for i in (2, 3, 4)
        ]
        row = build_site(rows, AFTER_MAY, TOWNS)["top"]["2026-05"][0]
        assert (row["pins"], row["confirmed"], row["scheduled"]) == (4, 1, 3)

    def test_an_event_spanning_two_months_ranks_whole_in_its_publication_month(self):
        rows = [
            _case(
                start_date="2026-05-31T12:00:00+00:00",
                notice_to_end_seconds=48 * 3600,
                end_local_date="2026-06-02",
            )
        ]
        site = build_site(rows, datetime(2026, 7, 5, tzinfo=UTC), TOWNS)
        assert site["top"]["2026-05"][0]["hours"] == 48.0
        assert site["top"]["2026-06"] == []

    def test_a_padded_reference_is_the_same_event(self):
        rows = [
            _case(id=1, reference_num="CAR1"),
            _case(id=2, reference_num="CAR1 ", full_lat=52.837),
            _case(id=3, reference_num="CAR1\xa0", full_lat=52.838),
        ]
        site = build_site(rows, AFTER_MAY, TOWNS)
        assert [(r["ref"], r["pins"]) for r in site["top"]["2026-05"]] == [("CAR1", 3)]
        assert site["counties"]["Carlow"]["months"]["2026-05"]["events"]["outage"] == 1

    def test_the_ranking_works_without_a_town_lookup(self):
        # every TestBuildSite case calls build_site this way
        top = build_site([_case()], AFTER_MAY)["top"]["2026-05"]
        assert len(top) == 1
        assert "area" not in top[0]


class TestDailyWindows:
    """The pure clock function behind a recurring window.

    A notice reading "daily from 10pm until 7am, from 9 July to 27 July" is
    eighteen nights of nine hours. Charged as one continuous block it was 385.2
    hours, which made a single Donegal event 9.9% of July 2026's national
    person-hours and the top row of the national ranking.
    """

    def _hours(self, windows):
        return sum((e - s).total_seconds() for s, e in windows) / 3600

    def test_a_nightly_window_expands_to_one_interval_per_night(self):
        windows = daily_windows(
            date(2026, 7, 9),
            time(22, 0),
            time(7, 0),
            _utc("2026-07-09T00:00:00+00:00"),
            _utc("2026-07-27T06:00:00+00:00"),
        )
        assert len(windows) == 18
        assert self._hours(windows) == 162.0

    def test_the_midnight_crossing_comes_from_the_times_not_the_wording(self):
        """The feed calls a 10pm-7am window "daily". A rule that trusted that word
        would produce a negative-length window; the times say it themselves."""
        windows = daily_windows(
            date(2026, 5, 1),
            time(22, 0),
            time(7, 0),
            _utc("2026-05-01T00:00:00+00:00"),
            _utc("2026-05-04T06:00:00+00:00"),
        )
        assert self._hours(windows) == 27.0  # 3 nights x 9h, not 3 x 15h
        assert all(e > s for s, e in windows)

    def test_a_same_day_window_closes_on_its_own_date(self):
        """The overnight offset must not leak into a window that doesn't cross."""
        windows = daily_windows(
            date(2026, 5, 4),
            time(8, 0),
            time(17, 0),
            _utc("2026-05-04T00:00:00+00:00"),
            _utc("2026-05-08T16:00:00+00:00"),
        )
        assert len(windows) == 5
        assert self._hours(windows) == 45.0
        assert windows[-1][1] == _utc("2026-05-08T16:00:00+00:00")

    def test_a_window_covering_the_whole_day_expands_to_nothing(self):
        """24h a day *is* continuous. Expanding would produce touching intervals
        that merge rejoins anyway, so the caller keeps its single interval."""
        assert (
            daily_windows(
                date(2026, 5, 1),
                time(9, 0),
                time(9, 0),
                _utc("2026-05-01T00:00:00+00:00"),
                _utc("2026-05-05T08:00:00+00:00"),
            )
            == []
        )

    def test_the_night_the_clocks_go_forward_is_an_hour_shorter(self):
        """These are wall-clock times: 10pm Irish is a different UTC instant either
        side of a transition, so the series is converted per date, not offset once."""
        windows = daily_windows(
            date(2027, 3, 27),
            time(22, 0),
            time(7, 0),
            _utc("2027-03-27T00:00:00+00:00"),
            _utc("2027-03-28T06:00:00+00:00"),
        )
        assert self._hours(windows) == 8.0

    def test_the_night_the_clocks_go_back_is_an_hour_longer(self):
        windows = daily_windows(
            date(2026, 10, 24),
            time(22, 0),
            time(7, 0),
            _utc("2026-10-24T00:00:00+00:00"),
            _utc("2026-10-25T07:00:00+00:00"),
        )
        assert self._hours(windows) == 10.0

    def test_a_window_already_open_at_publication_is_clipped_not_dropped(self):
        """A notice published mid-series must keep the remainder of the window it
        was published inside — hence seeding the loop a day early."""
        windows = daily_windows(
            date(2026, 5, 1),
            time(22, 0),
            time(7, 0),
            _utc("2026-05-02T02:00:00+00:00"),
            _utc("2026-05-04T06:00:00+00:00"),
        )
        assert windows[0] == (_utc("2026-05-02T02:00:00+00:00"), _utc("2026-05-02T06:00:00+00:00"))

    def test_a_series_starting_after_the_span_ends_expands_to_nothing(self):
        assert (
            daily_windows(
                date(2026, 9, 1),
                time(22, 0),
                time(7, 0),
                _utc("2026-05-01T00:00:00+00:00"),
                _utc("2026-05-04T06:00:00+00:00"),
            )
            == []
        )


def _recurring(**overrides):
    """The DON00115765 shape: nightly 22:00-07:00 published as one notice.

    Published 1 May 09:00Z, running until 8 May 07:00 local (06:00Z) — a 165h
    span that covers 63h across 7 nights.
    """
    base = {
        "start_date": "2026-05-01T09:00:00+00:00",
        "end_source": "scheduled_end_with_time",
        "end_local_date": "2026-05-08",
        "end_local_time": "07:00",
        "end_recurrence": "daily",
        "end_window_open": "22:00",
        "end_window_close": "07:00",
        "end_window_first_date": "2026-05-01",
        "notice_to_end_seconds": 165 * 3600.0,
    }
    return _case(**(base | overrides))


class TestRecurrenceGuard:
    """What resolve_case believes. A refusal is a numeric no-op — it keeps the
    single interval it would have used anyway — which is what lets these checks
    be as suspicious as they are."""

    def _resolve(self, row):
        return resolve_case(row, {}, NOW)

    def test_a_notice_claiming_no_recurrence_keeps_its_single_interval(self):
        """The no-op proof for the 9,000-odd rows that are not recurring."""
        case = self._resolve(_case())
        assert case.rec == "none"
        assert len(case.intervals) == 1

    def test_a_recurring_notice_expands(self):
        case = self._resolve(_recurring())
        assert case.rec == "expanded"
        assert len(case.intervals) == 7

    def test_a_close_time_contradicting_the_reported_end_is_refused(self):
        """The prompt requires the reported end to be the last date *at the
        window's closing time*, so a disagreement is the model contradicting
        itself — and the field that survives is the one the eval round validates."""
        case = self._resolve(_recurring(end_local_time="12:02"))
        assert case.rec.startswith("refused")
        assert len(case.intervals) == 1

    def test_a_completion_update_expands_without_the_cross_check(self):
        """Its local_time is the completion, not a window close, so the
        cross-check is unavailable. Refusing them would drop the recurring inputs
        to the completion median — and, because coverage is unioned per event, one
        refused pin re-covers every gap the others carved out."""
        case = self._resolve(_recurring(end_source="completion_update", end_local_time="12:02"))
        assert case.rec == "expanded_observed"
        assert len(case.intervals) > 1

    def test_a_single_window_claim_falls_back_to_one_interval(self):
        """Nearly every notice contains something like "from 9am until 5pm", so a
        one-window recurrence is the cheapest false positive to make."""
        case = self._resolve(
            _recurring(
                end_local_date="2026-05-02",
                notice_to_end_seconds=21 * 3600.0,
                end_window_first_date="2026-05-01",
            )
        )
        assert case.rec == "refused: single window in span"
        assert len(case.intervals) == 1

    def test_an_unrecognised_recurrence_value_is_refused(self):
        """Fails closed, so a future prompt can widen the vocabulary without
        silently changing the arithmetic first."""
        case = self._resolve(_recurring(end_recurrence="weekdays"))
        assert case.rec == "none"
        assert len(case.intervals) == 1

    def test_unparseable_window_fields_are_refused(self):
        case = self._resolve(_recurring(end_window_open="10pm"))
        assert case.rec.startswith("refused")
        assert len(case.intervals) == 1

    def test_a_boil_notice_never_expands_even_when_a_window_is_claimed(self):
        """boil_notice_fate owns that class outright: its end is a paired lift,
        never its own text."""
        case = self._resolve(
            _recurring(
                work_category="boil_notice_issued",
                boil_water_notice=1,
                status="Open",
            )
        )
        assert case.rec == "none"
        assert len(case.intervals) == 1

    def test_recurrence_is_ignored_when_the_span_was_nulled(self):
        """The 532 cases whose notice was published after its own works window
        keep their token footprint; a new field must not reopen them."""
        case = self._resolve(_recurring(notice_to_end_seconds=None, status="Closed"))
        assert case.rec == "none"
        assert case.intervals == [
            (_utc("2026-05-01T09:00:00+00:00"), _utc("2026-05-01T09:00:01+00:00"))
        ]


class TestRecurringIntervals:
    """What a recurring window contributes.

    Since a scheduled repeating window is classed as a restriction (see
    `classify`), none of these accrue person-hours — the assertions are on the
    intervals themselves and on what the county still shows, which is what the
    expansion is now for.
    """

    def _hours(self, row):
        case = resolve_case(row, {}, NOW, None)
        return sum((e - s).total_seconds() for s, e in case.intervals) / 3600

    def test_a_nightly_series_covers_its_windows_not_the_elapsed_span(self):
        assert self._hours(_recurring()) == 63.0  # 7 nights x 9h, not the 165h span

    def test_a_recurring_event_is_not_an_outage_notice(self):
        """A scheduled repeating window is demand management, whatever the title
        says — the rule that stopped one Donegal nightly regime being the largest
        figure on the site while the same villages' April notice counted zero."""
        month = build_site([_recurring()], NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["outage_notices"] == 0
        assert month["events"]["outage"] == 0
        assert month["events"]["degraded"] == 1

    def test_every_night_of_a_series_still_colours_its_day_bar(self):
        """Reclassifying must change the price, not the visibility — a reader
        looking at the county still sees something on every day it ran."""
        days = build_site([_recurring()], NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert [d[0] for d in days["days"][:8]] == ["degraded"] * 8

    def test_pins_with_different_series_ends_union_to_the_longest(self):
        rows = [
            _recurring(id=1),
            _recurring(id=2, end_local_date="2026-05-06", notice_to_end_seconds=117 * 3600.0),
        ]
        month = build_site(rows, NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["events"]["degraded"] == 1

    def test_a_long_series_still_accrues_at_most_fourteen_days_of_presence(self):
        """CAP_DAYS is the backstop against a schedule running for months; it must
        survive interval-by-interval, not just on the collapsed span."""
        rows = [
            _recurring(
                start_date="2026-05-01T00:00:00+00:00",
                end_local_date="2026-06-30",
                end_window_open="12:00",
                end_window_close="18:00",
                end_local_time="18:00",
                notice_to_end_seconds=1458 * 3600.0,
            )
        ]
        case = resolve_case(rows[0], {}, NOW)
        assert len(case.intervals) == 14
        assert case.intervals[-1][1] <= _utc("2026-05-15T00:00:00+00:00")

    def test_a_recurring_event_stays_out_of_the_completion_median(self):
        """The median is over supply disruptions, and a restriction is not one.
        Excluding them also keeps the headline comparing like with like: "how long
        did the works take" means something different for a nightly regime."""
        month = build_site(
            [_recurring(end_source="completion_update", end_local_time="12:02")],
            NOW,
        )["counties"]["Carlow"]["months"]["2026-05"]
        assert month["median_completion_h"] is None
        assert month["completed_n"] == 0

    def test_an_event_is_credited_to_the_month_it_was_published(self):
        """The median loop keys on publication, not on the first interval's start.
        Those coincide for every event that currently reaches it — only a
        recurring series can open in a later month, and those are restrictions
        now — so this is a guard rather than a live correction."""
        rows = [
            _case(
                start_date="2026-05-31T09:00:00+00:00",
                end_local_date="2026-06-02",
                notice_to_end_seconds=48 * 3600.0,
            )
        ]
        site = build_site(rows, datetime(2026, 7, 1, tzinfo=UTC))
        months = site["counties"]["Carlow"]["months"]
        assert months["2026-05"]["completed_n"] == 1
        assert months["2026-06"]["completed_n"] == 0


class TestRecurrenceReport:
    """Printed on every build, matching backfill_work_category's unmatched-title
    report: a prompt that starts hallucinating recurrence would otherwise show up
    only as person-hours quietly falling."""

    def _report(self, rows):
        cases = [resolve_case(r, {}, NOW) for r in rows]
        pin_tags = {}
        for case in cases:
            pin_tags.setdefault((case.county, case.ref), []).append(case.rec)
        return recurrence_report([case for case in cases if case.rec != "none"], pin_tags)

    def _cases(self, rows):
        return [c for c in (resolve_case(r, {}, NOW) for r in rows) if c.rec != "none"]

    def test_nothing_claiming_recurrence_prints_nothing(self):
        assert recurrence_report(self._cases([_case()])) == []

    def test_an_expanded_series_reports_covered_against_continuous_hours(self):
        report = "\n".join(recurrence_report(self._cases([_recurring()])))
        assert "1 expanded" in report
        assert "63h charged where the continuous rule charged 165h" in report

    def test_a_refusal_is_reported_with_its_reason(self):
        report = "\n".join(recurrence_report(self._cases([_recurring(end_local_time="12:02")])))
        assert "refused: close time 07:00 != reported end time 12:02" in report

    def test_an_event_mixing_expanded_and_refused_pins_is_flagged(self):
        rows = [_recurring(id=1), _recurring(id=2, end_local_time="12:02")]
        report = "\n".join(self._report(rows))
        assert "mix expanded and unexpanded pins" in report
        assert "Carlow CAR00000001  1/2 pins expanded" in report

    def test_a_pin_that_claimed_no_window_at_all_still_flags_the_event(self):
        """The failure this report exists to catch, and the one it originally
        missed. DON00115765 published 17 notices describing a nightly window and
        one completion update describing none; the completion pin's continuous
        interval re-covered every gap the other seventeen carved out, and a check
        that looked only at pins *with* a claim could not see it. Its rec tag is
        "none", exactly like a burst main's, so it has to be counted per event."""
        rows = [_recurring(id=1), _case(id=2, end_source="completion_update")]
        report = "\n".join(self._report(rows))
        assert "mix expanded and unexpanded pins" in report
        assert "1/2 pins expanded (1x none)" in report

    def test_an_event_whose_pins_all_expand_is_not_flagged(self):
        report = "\n".join(self._report([_recurring(id=1), _recurring(id=2)]))
        assert "mix expanded" not in report


class TestSharedWindows:
    """A repeating window belongs to the works, not to the notice describing them.

    Uisce publishes one event as many pins over several days, and the pin
    carrying the completion update reports no window — reasonably, since a
    finished job has no forward schedule. But coverage is unioned per
    reference_num, so that pin's continuous interval re-covers every gap its
    siblings carved out: DON00115765 had 17 of 18 pins expanded on the first v3
    run and still kept 354h of its 385h.
    """

    def _completion_pin(self, **overrides):
        """A pin of the same event reporting a completion and no window.

        Published 1 May 00:00Z, complete 8 May 03:00 local = 02:00Z — deliberately
        *inside* the 22:00-07:00 night window, so the inherited series has to be
        truncated mid-window at the completion rather than run to 07:00.
        """
        return _case(
            id=2,
            end_source="completion_update",
            end_local_date="2026-05-08",
            end_local_time="03:00",
            notice_to_end_seconds=170 * 3600.0,
            **overrides,
        )

    def test_a_pin_with_no_window_inherits_one_from_its_sibling(self):
        rows = [_recurring(id=1), self._completion_pin()]
        shared = event_windows(rows)
        case = resolve_case(rows[1], {}, NOW, shared[("Carlow", "CAR00000001")])
        assert case.rec == "expanded_inherited"
        assert len(case.intervals) > 1

    def test_the_inherited_window_still_stops_at_the_pin_s_own_end(self):
        """This is what makes borrowing safe rather than a guess: the completion
        pin takes the schedule and then stops when it says the works stopped."""
        rows = [_recurring(id=1), self._completion_pin()]
        shared = event_windows(rows)
        case = resolve_case(rows[1], {}, NOW, shared[("Carlow", "CAR00000001")])
        # the final night is cut at the completion instant, not run to its 07:00 close
        assert case.intervals[-1] == (
            _utc("2026-05-07T21:00:00+00:00"),
            _utc("2026-05-08T02:00:00+00:00"),
        )

    def test_the_whole_event_is_one_restriction_once_the_last_pin_inherits(self):
        """Inheritance is what keeps the event coherent: without it the completion
        pin stays an outage inside a restriction event, and the per-reference
        union charges its continuous interval in full."""
        rows = [_recurring(id=1), self._completion_pin()]
        month = build_site(rows, NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["outage_notices"] == 0
        assert month["events"] == {"outage": 0, "quality": 0, "degraded": 1, "maintenance": 0}

    def test_an_event_no_pin_gave_a_window_is_untouched(self):
        """Inheritance must not invent a window for an ordinary event."""
        rows = [_case(id=1), _case(id=2)]
        assert event_windows(rows) == {}
        case = resolve_case(rows[0], {}, NOW, None)
        assert case.rec == "none"
        assert len(case.intervals) == 1

    def test_a_window_is_not_shared_across_different_events(self):
        rows = [_recurring(id=1), _case(id=2, reference_num="CAR00000002")]
        shared = event_windows(rows)
        assert ("Carlow", "CAR00000002") not in shared

    def test_an_inherited_window_faces_the_same_cross_check(self):
        """If a sibling's closing time disagrees with this pin's own scheduled
        end, the two notices describe different things and the loan is refused."""
        rows = [
            _recurring(id=1),
            _case(
                id=2,
                end_source="scheduled_end_with_time",
                end_local_time="15:00",
                end_local_date="2026-05-08",
                notice_to_end_seconds=170 * 3600.0,
            ),
        ]
        shared = event_windows(rows)
        case = resolve_case(rows[1], {}, NOW, shared[("Carlow", "CAR00000001")])
        assert case.rec.startswith("refused")
        assert len(case.intervals) == 1

    def test_a_pin_with_no_end_signal_never_inherits(self):
        """Recurrence lives under has_end. An open case accruing to now must keep
        that behaviour whatever its siblings reported."""
        rows = [
            _recurring(id=1),
            _case(
                id=2,
                status="Open",
                notice_to_end_seconds=None,
                end_source="not_found",
                end_local_date=None,
            ),
        ]
        shared = event_windows(rows)
        case = resolve_case(rows[1], {}, NOW, shared[("Carlow", "CAR00000001")])
        assert case.rec == "none"
        assert len(case.intervals) == 1

    def test_the_commonest_window_wins_when_pins_disagree(self):
        """No event in the corpus disagrees today; the rule exists so that one
        does not resolve itself differently from build to build."""
        rows = [
            _recurring(id=1),
            _recurring(id=2),
            _recurring(
                id=3, end_window_open="20:00", end_window_close="06:00", end_local_time="06:00"
            ),
        ]
        assert event_windows(rows)[("Carlow", "CAR00000001")] == ("22:00", "07:00", "2026-05-01")

    def test_an_incomplete_window_does_not_stand_in_the_vote(self):
        """TIP00116073, 2026-09-13: "nightly from 8pm until 10am until 18
        September" names no first date, so five of its eight pins reported none
        and three did. Sorting the two shapes against each other raised a
        TypeError and failed the build; an incomplete window is refused wherever
        it is read, so it does not get to deny a sibling a usable one either."""
        rows = [
            _recurring(id=1, end_window_first_date=None),
            _recurring(id=2, end_window_first_date=None),
            _recurring(id=3),
        ]
        assert event_windows(rows)[("Carlow", "CAR00000001")] == ("22:00", "07:00", "2026-05-01")

    def test_an_event_whose_every_window_is_incomplete_keeps_its_key(self):
        """The key set is the recurrence signal recurring_events seeds from, so a
        window the extraction only half-reported must not quietly turn the event
        back into an outage. There is just nothing for a sibling to inherit."""
        key = ("Carlow", "CAR00000001")
        rows = [_recurring(id=1, end_window_open=None), self._completion_pin()]
        shared = event_windows(rows)
        assert shared == {key: None}
        keys = recurring_events(rows, shared)
        assert key in keys
        # as every corpus caller resolves it: the severity signal is the key, not
        # the window, so the sibling stays inside a restriction with nothing to
        # inherit rather than becoming an outage pin in the middle of one
        case = resolve_case(rows[1], {}, NOW, shared[key], key in keys)
        assert case.sev == "degraded"
        assert case.rec == "none"
        assert len(case.intervals) == 1

    def test_a_whole_day_window_does_not_stand_in_the_vote_either(self):
        """`_read_window` decides what stands for election, so the vote and the
        refusal cannot disagree about what is honourable. Two whole-day claims are
        live in the corpus (2026-09-13: COR00115518 16:00-16:00, WAT00118181
        12:00-12:00), each the only pin of its event, so this costs nothing today
        and stops a pin's usable window losing to one when it does not."""
        rows = [
            _recurring(id=1, end_window_open="16:00", end_window_close="16:00"),
            _recurring(id=2, end_window_open="16:00", end_window_close="16:00"),
            _recurring(id=3),
        ]
        assert event_windows(rows)[("Carlow", "CAR00000001")] == ("22:00", "07:00", "2026-05-01")

    def test_an_inherited_pin_counts_as_expanded_in_the_report(self):
        """Its tag has to start with "expanded" or the mixed-event check would
        flag the very event inheritance just repaired."""
        rows = [_recurring(id=1), self._completion_pin()]
        shared = event_windows(rows)
        cases = [resolve_case(r, {}, NOW, shared.get(("Carlow", "CAR00000001"))) for r in rows]
        tags = {("Carlow", "CAR00000001"): [c.rec for c in cases]}
        report = "\n".join(recurrence_report([c for c in cases if c.rec != "none"], tags))
        assert "mix expanded" not in report
        assert "inherit one from a sibling pin" in report
        assert "22:00-07:00 from 2026-05-01" in report


class TestEventNaming:
    """One event, one area name, decided over all its pins.

    The open list and the national top ten used to name an event by different
    rules, so a six-pin burst could read "Allenwood" in one place and
    "Prosperous" in the other, of the same event on the same page.
    """

    TOWNS = TownLookup(
        [
            ("SA1", "X", "Exton", "Carlow", 52.836, -6.926, 100),
            ("SA2", "Z", "Zedbury", "Carlow", 52.900, -6.926, 900),
        ]
    )

    def _pins(self, **overrides):
        # id 1 is published first and lies in Zedbury; ids 2 and 3 lie in Exton.
        # So first-pin-wins and most-pins disagree, which is the point.
        return [
            _case(id=1, full_lat=52.900, **overrides),
            _case(id=2, full_lat=52.836, **overrides),
            _case(id=3, full_lat=52.8361, **overrides),
        ]

    def test_an_event_is_named_for_where_most_of_its_pins_are(self):
        site = build_site(self._pins(), datetime(2026, 6, 15, tzinfo=UTC), self.TOWNS)
        assert [r["area"] for r in site["top"]["2026-05"]] == ["Exton"]

    def test_the_open_list_and_the_top_ten_agree_on_the_area(self):
        """The whole point: both read the same decision."""
        now = datetime(2026, 6, 15, tzinfo=UTC)
        site = build_site(self._pins(), now, self.TOWNS)
        top_area = {r["area"] for r in site["top"]["2026-05"]}
        rows = self._pins(
            status="Open", notice_to_end_seconds=None, end_source="not_found", end_local_date=None
        )
        county = build_site(rows, now, self.TOWNS)["counties"]["Carlow"]
        open_area = {c["area"] for c in county["open"]}
        assert len(open_area) == 1
        assert {self.TOWNS.label(code) for code in open_area} == top_area

    def test_a_tie_goes_to_the_earliest_pin_then_the_lowest_id(self):
        early, late = _utc("2026-05-01T00:00:00+00:00"), _utc("2026-05-02T00:00:00+00:00")
        assert event_area([(late, 1, "X"), (early, 2, "Z")]) == "Z"
        assert event_area([(early, 2, "X"), (early, 1, "Z")]) == "Z"

    def test_an_unplaced_pin_never_names_an_event_a_placed_pin_can(self):
        start = _utc("2026-05-01T00:00:00+00:00")
        assert event_area([(start, 1, UNPLACED), (start, 2, UNPLACED), (start, 3, "X")]) == "X"
        assert event_area([(start, 1, UNPLACED)]) == UNPLACED

    def test_an_event_is_never_named_after_an_area_no_pin_was_placed_in(self):
        now = datetime(2026, 6, 15, tzinfo=UTC)
        rows = self._pins(
            status="Open", notice_to_end_seconds=None, end_source="not_found", end_local_date=None
        )
        county = build_site(rows, now, self.TOWNS)["counties"]["Carlow"]
        homes = {self.TOWNS.place(r["full_lat"], r["full_lon"], "Carlow") for r in rows}
        for case in county["open"]:
            assert case["area"] in homes
            assert case["area"] in county["towns"]


class TestDescribesRecurrence:
    """Detection, which is the easy half — the window *values* are what needed a
    language model. Keying severity off this is why classification no longer
    waits on a corpus re-run to be right."""

    def test_matches_the_wordings_the_feed_uses(self):
        for text in (
            "works nightly from 10pm",
            "daily from 9pm until 9am",
            "each night from 11pm",
            "overnight from 10pm until 7am",
        ):
            assert describes_recurrence(text), text

    def test_does_not_match_a_single_continuous_period(self):
        assert not describes_recurrence("Works will take place from 9am on 3 June until 5pm.")

    def test_sees_through_markup(self):
        assert describes_recurrence("<p>Works take place<br>nightly from 10pm</p>")

    def test_an_absent_description_is_not_recurring(self):
        assert not describes_recurrence(None)

    def test_the_two_signals_are_combined_not_substituted(self):
        """They fail in opposite directions: the extraction misses a window when
        the notice also carries a completion update, and the text misses the
        enumerated form that names its days instead of saying "daily"."""
        text_only = _case(
            id=1, reference_num="CAR1", description="Works take place nightly from 10pm until 7am."
        )
        model_only = _case(
            id=2,
            reference_num="CAR2",
            end_recurrence="daily",
            description="from 10am until 6pm on 5 and 6 May",
            end_window_open="10:00",
            end_window_close="18:00",
            end_window_first_date="2026-05-05",
        )
        rows = [text_only, model_only]
        keys = recurring_events(rows, event_windows(rows))
        assert ("Carlow", "CAR1") in keys
        assert ("Carlow", "CAR2") in keys

    def test_a_recurring_text_downgrades_even_with_no_extracted_window(self):
        """The eight events a human review found charged as continuous outages:
        every one is a completion notice whose window the model suppressed."""
        row = _case(description="Works are scheduled nightly from 11pm until 7am, 5 to 15 June.")
        assert resolve_case(row, {}, NOW).sev == "degraded"


class TestHealthNotices:
    """Boil-water, do-not-drink and do-not-consume notices are published beside
    the grade rather than folded into it. Whether the water is safe to drink is a
    different question from how much of it there was, and one letter cannot
    answer both — a notice reaching 200 people used to make a county read
    identically to one that lost supply county-wide."""

    def _notice(self, **overrides):
        return _case(
            work_category="boil_notice_issued",
            boil_water_notice=1,
            status="Open",
            notice_to_end_seconds=None,
            end_source="not_found",
            end_local_date=None,
            **overrides,
        )

    def test_a_health_notice_is_counted_without_touching_the_count(self):
        site = build_site([self._notice()], NOW)
        month = site["counties"]["Carlow"]["months"]["2026-05"]
        assert month["health_n"] == 1
        assert month["outage_notices"] == 0
        assert month["events"]["quality"] == 1

    def test_a_county_with_no_health_notice_reports_zero(self):
        month = build_site([_case()], NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["health_n"] == 0

    def test_discolouration_is_a_quality_event_but_not_a_health_notice(self):
        """It shows as a quality event and always did; it never knocked, and it
        does not raise the marker either."""
        rows = [_case(work_category="discolouration", boil_water_notice=0)]
        month = build_site(rows, NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["events"]["quality"] == 1
        assert month["health_n"] == 0

    def test_a_feed_flag_alone_no_longer_raises_the_marker(self):
        """The inverse of what this pinned before. A burst main carrying the
        feed's do_not_drink flag but no drinking-water language in its text is a
        burst main: it accrues as an outage and raises no marker. Nine such cases
        were painting a warning across eight county-months (2026-08-18)."""
        rows = [_case(work_category="burst_main", do_not_drink=1)]
        month = build_site(rows, NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["health_n"] == 0
        assert month["events"]["outage"] == 1

    def test_a_consumption_notice_still_raises_the_marker(self):
        """Dropping the flags must not cost a real notice its marker: every
        legitimate flagged case on file is already one of these categories."""
        rows = [_case(work_category="consumption_notice_issued", do_not_drink=0)]
        month = build_site(rows, NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["health_n"] == 1

    def test_an_outage_still_counts_with_a_notice_present(self):
        """The two are independent: the letter moves on outage notices, the
        marker on whether a health notice is active."""
        rows = [
            _case(
                id=1,
                reference_num="CAR1",
                notice_to_end_seconds=300 * 3600.0,
                end_local_date="2026-05-13",
            ),
            self._notice(id=2, reference_num="CAR2"),
        ]
        month = build_site(rows, NOW)["counties"]["Carlow"]["months"]["2026-05"]
        assert month["outage_notices"] == 1
        assert month["health_n"] == 1


def _history(rows, now=NOW, towns=TOWNS, county="Carlow", code="T1"):
    """The events one area's history renders, for the common single-area case."""
    site = build_site(rows, now, towns)
    return site["history"][county][code]["events"]


class TestAreaHistory:
    """Every notice ever published in one area.

    Not in data.js: all of it together is twice the payload, so it is written to
    per-county shards the page loads on demand. What is tested here is the
    regrouping and, mostly, the two places where saying nothing is the only
    honest answer.
    """

    def test_one_event_becomes_one_record(self):
        events = _history([_case(start_date=MAY_1)])
        assert len(events) == 1
        assert events[0] == {
            "ref": "CAR00000001",
            "title": "Burst Water Main - Carlow",
            "sev": "outage",
            "start": "2026-05-01",
            "pins": 1,
            "hours": 24.0,
            "confirmed": 1,
            "loc": "Somewhere",
            "closed": "2026-05-02",
        }

    def test_the_last_charged_day_is_carried_when_it_differs_from_the_first(self):
        """The county bar finds a day's events by [start, end]; a one-day event
        omits the end, the sparse rule the rest of the record follows."""
        assert "end" not in _history([_case(start_date=MAY_1)])[0]
        three_days = _history([_case(start_date=MAY_1, notice_to_end_seconds=3 * 86400.0)])[0]
        assert three_days["end"] == "2026-05-03"  # ends 4 May 00:00, so the 3rd
        recurring = _history([_recurring()], now=AFTER_MAY)[0]
        assert recurring["end"] == "2026-05-08"
        open_case = _history(
            [
                _case(
                    status="Open",
                    notice_to_end_seconds=None,
                    end_source="not_found",
                    end_local_date=None,
                )
            ]
        )[0]
        assert open_case["end"] == "2026-05-10"  # accrues to NOW, 01:00 Irish on the 10th

    def test_an_event_with_no_end_carries_its_publication_day_alone(self):
        rows = [
            _case(id=1, reference_num="CAR1", notice_to_end_seconds=3 * 86400.0),
            _case(
                id=2,
                reference_num="CAR2",
                status="Closed",
                start_date="2026-05-05T00:00:00+00:00",
                notice_to_end_seconds=None,
                end_source="not_found",
                end_local_date=None,
            ),
        ]
        event = next(e for e in _history(rows) if e["ref"] == "CAR2")
        assert event["start"] == "2026-05-05"
        assert not {"from", "end", "hours"} & set(event)

    def test_an_event_ended_before_publication_is_dated_by_its_publication(self):
        rows = [
            _case(id=1, reference_num="CAR1"),
            _case(
                id=2,
                reference_num="CAR2",
                status="Closed",
                start_date="2026-05-09T00:00:00+00:00",
                notice_to_end_seconds=None,
                end_source="completion_update",
                end_local_date="2026-05-05",
                end_local_time="12:00",
            ),
        ]
        event = next(e for e in _history(rows) if e["ref"] == "CAR2")
        assert event["start"] == "2026-05-09"
        assert not {"from", "end"} & set(event)

    def test_every_coloured_day_lists_an_event_of_its_colour(self):
        """The predicate dayEventsHtml applies, over the shapes that colour a
        day: observed, no end, ended before publication, open."""
        rows = [
            _case(id=1, reference_num="CAR1", notice_to_end_seconds=3 * 86400.0),
            _case(
                id=2,
                reference_num="CAR2",
                status="Closed",
                start_date="2026-05-05T00:00:00+00:00",
                notice_to_end_seconds=None,
                end_source="not_found",
                end_local_date=None,
            ),
            _case(
                id=3,
                reference_num="CAR3",
                status="Closed",
                start_date="2026-05-20T00:00:00+00:00",
                notice_to_end_seconds=None,
                end_source="completion_update",
                end_local_date="2026-05-12",
                end_local_time="12:00",
            ),
            _open(
                id=4,
                reference_num="CAR4",
                work_category="investigation",
                start_date="2026-05-25T00:00:00+00:00",
            ),
        ]
        site = build_site(rows, AFTER_MAY, TOWNS)
        events = site["history"]["Carlow"]["T1"]["events"]
        days = site["counties"]["Carlow"]["months"]["2026-05"]["days"]
        coloured = [(f"2026-05-{i + 1:02d}", sev) for i, (sev,) in enumerate(days) if sev]
        assert len(coloured) > 5
        for day, sev in coloured:
            listed = [
                e
                for e in events
                if (e.get("from") or e["start"]) <= day <= (e.get("end") or e["start"])
            ]
            assert any(e["sev"] == sev for e in listed), day

    def test_the_day_list_reads_the_first_charged_day(self):
        assert "(record.from || record.start) > dayPick" in _app_fn("dayEventsHtml")

    def test_an_open_event_counts_its_hours_to_the_build_not_its_scheduled_end(self):
        """Louth LOU00120479 read 240.8h "so far" 198h after it went up."""
        rows = [
            _open(
                start_date="2026-05-08T00:00:00+00:00",
                notice_to_end_seconds=5 * 86400.0,
                end_source="scheduled_end_with_time",
                end_local_date="2026-05-13",
                end_local_time="01:00",
            )
        ]
        event = _history(rows)[0]
        assert event["open"] == 1
        assert event["hours"] == 48.0  # 8 May -> NOW, not the 120h scheduled
        assert event["end"] == "2026-05-13"  # the days ahead, to 01:00 Irish on the 13th

    def test_an_open_event_that_has_not_started_has_no_hours_so_far(self):
        """38 of 271 open events on the 2026-09-23 release: "Mon 5 Oct - 7.2h so
        far - still open" on the build of 24 September."""
        rows = [
            _open(
                start_date="2026-05-20T08:00:00+00:00",
                notice_to_end_seconds=8 * 3600.0,
                end_source="scheduled_end_with_time",
                end_local_date="2026-05-20",
                end_local_time="17:00",
            )
        ]
        event = _history(rows)[0]
        assert event["open"] == 1 and event["scheduled"] == 1
        assert "hours" not in event and "span_h" not in event and event["ahead"] == 1
        row = _events_html([event])
        assert "so far" not in row and "still open" not in row
        assert "not started yet" in row

    def test_a_token_is_never_printed_as_hours_so_far(self):
        # open in the feed, its own scheduled end before publication: a token
        # second, which is not a measurement
        rows = [
            _open(
                id=1,
                reference_num="EST1",
                end_source="scheduled_end_with_time",
                notice_to_end_seconds=None,
                end_local_date="2026-05-02",
                end_local_time="12:00",
                start_date="2026-05-03T09:00:00+00:00",
            )
        ]
        rows += [_case(id=i, reference_num=f"CAR{i}", status="Closed") for i in range(2, 7)]
        events = {e["ref"]: e for e in _history(rows)}
        assert events["EST1"]["open"] == 1
        assert "hours" not in events["EST1"] and "ahead" not in events["EST1"]

    def test_a_closed_event_counts_only_the_hours_already_past(self):
        rows = [
            _case(
                status="Closed",
                start_date="2026-05-08T00:00:00+00:00",
                notice_to_end_seconds=5 * 86400.0,
                end_source="scheduled_end_with_time",
                end_local_date="2026-05-13",
                end_local_time="01:00",
            )
        ]
        assert _history(rows)[0]["hours"] == 48.0

    def test_the_app_says_an_open_event_has_not_started(self):
        assert 'if (record.ahead) return "not started yet";' in _app_fn("historyDuration")
        assert "record.open && !record.ahead ? `open since" in _app_fn("historyRow")
        assert "notice.ahead || notice.since > today" in _app_fn("openGroups")

    def test_a_multi_pin_event_is_one_record_counting_its_pins(self):
        """The same rule the top ten uses: "was this confirmed complete?" is a
        count across the event's notices, never a boolean."""
        rows = [_case(id=1)] + [
            _case(id=i, end_source="scheduled_end_with_time") for i in (2, 3, 4)
        ]
        events = _history(rows)
        assert len(events) == 1
        assert (events[0]["pins"], events[0]["confirmed"], events[0]["scheduled"]) == (4, 1, 3)

    def test_a_closed_event_that_never_reported_an_end_has_no_duration(self):
        """It carries resolve_case's token one-second footprint, so publishing a
        duration would print 0.0h — a measurement that was never made. 801 events
        in the live corpus are this shape."""
        rows = [
            _case(
                status="Closed",
                notice_to_end_seconds=None,
                end_source="not_found",
                end_local_date=None,
            )
        ]
        event = _history(rows)[0]
        assert "hours" not in event
        assert "span_h" not in event
        assert "confirmed" not in event and "scheduled" not in event
        assert "open" not in event

    def test_an_open_event_with_no_signal_reports_the_time_so_far(self):
        """Unlike the closed case above, this one is still running and is being
        charged for it — so the hours are real, and the page says "at least"."""
        rows = [
            _case(
                status="Open",
                notice_to_end_seconds=None,
                end_source="not_found",
                end_local_date=None,
            )
        ]
        event = _history(rows)[0]
        assert event["open"] == 1
        assert event["hours"] == 9 * 24.0  # May 1 -> NOW, under the 14-day cap
        assert "closed" not in event

    def test_a_recurring_window_reports_covered_hours_and_its_span(self):
        """63h of works across seven nights. Publishing only the span would
        restate the bug the recurrence work exists to fix.

        The span is the window series' own — first opening to last close, 1 May
        22:00 local to 8 May 07:00 — not the 165h notice-to-end, which starts at
        publication 13 hours before the first window opened. "The repeating
        window spanned this long" is a claim about the windows.
        """
        event = _history([_recurring()], now=AFTER_MAY)[0]
        assert event["hours"] == 63.0
        assert event["span_h"] == 153.0

    def test_a_single_interval_event_omits_the_span(self):
        assert "span_h" not in _history([_case()])[0]

    def test_the_worst_severity_across_an_events_pins_wins(self):
        """An event is a reference_num, not a severity slice: a burst published
        alongside its own leak detection notice is a burst."""
        rows = [_case(id=1), _case(id=2, work_category="leak_detection")]
        event = _history(rows)[0]
        assert event["sev"] == "outage"
        assert event["pins"] == 2

    def test_a_works_event_is_kept_not_only_disruptions(self):
        """The county metrics rank supply disruptions; a history that showed only
        those would answer a narrower question than the one the reader asked."""
        event = _history([_case(work_category="leak_detection")])[0]
        assert event["sev"] == "maintenance"

    def test_a_boil_notice_closed_by_its_paired_lift_reads_confirmed(self):
        issue = _case(
            work_category="boil_notice_issued",
            boil_water_notice=1,
            status="Open",
            notice_to_end_seconds=None,
            location="Ardfinnan Public Water Supply",
            reference_num="TIP1",
        )
        lift = _case(
            id=99,
            work_category="boil_notice_lifted",
            status="Closed",
            notice_to_end_seconds=None,
            location="Ardfinnan Regional Water Supply Scheme",
            reference_num="TIP2",
            start_date="2026-05-03T00:00:00+00:00",
        )
        # the lift is good news and is never an event of its own (IGNORE_CATS)
        events = _history([issue, lift])
        assert [e["ref"] for e in events] == ["TIP1"]
        assert events[0]["confirmed"] == 1
        assert events[0]["health"] == 1
        assert events[0]["hours"] == 48.0  # 1 May -> the lift on the 3rd

    def test_a_closed_event_carries_the_date_it_was_seen_to_close(self):
        rows = [_scheduled(status="Closed", closed_at="2026-05-06T04:00:00+00:00")]
        assert _history(rows)[0]["closed"] == "2026-05-06"

    def test_the_newest_event_is_first(self):
        rows = [
            _case(id=1, reference_num="CAR1"),
            _case(id=2, reference_num="CAR2", start_date="2026-05-04T00:00:00+00:00"),
        ]
        assert [e["ref"] for e in _history(rows)] == ["CAR2", "CAR1"]

    def test_the_start_is_the_earliest_publication_across_the_pins(self):
        """Rows arrive in id order, not start_date order."""
        rows = [
            _case(id=1, start_date="2026-05-04T00:00:00+00:00"),
            _case(id=2, start_date="2026-05-01T00:00:00+00:00"),
        ]
        assert _history(rows)[0]["start"] == "2026-05-01"

    def test_a_record_carries_no_estimate_of_the_people_reached(self):
        assert "people" not in _history([_case()])[0]

    def test_a_pin_outside_its_county_lands_in_the_unplaced_bucket(self):
        towns = TownLookup([("SA1", "T1", "Blessington", "Wicklow", 52.836, -6.926, 1000)])
        site = build_site([_case()], NOW, towns)
        area = site["history"]["Carlow"][UNPLACED]
        assert area["name"] == UNPLACED_LABEL
        assert len(area["events"]) == 1

    def test_one_reference_published_in_two_counties_appears_in_both(self):
        """16 reference numbers do this. Each half is its own notice in its own
        county's count, so two records is the honest rendering, not a duplicate."""
        towns = TownLookup(
            [
                ("SA1", "T1", "Testtown", "Carlow", 52.836, -6.926, 1000),
                ("SA2", "T2", "Kilcullen", "Kildare", 53.15, -6.8, 500),
            ]
        )
        rows = [_case(id=1), _case(id=2, county="Kildare", full_lat=53.15, full_lon=-6.8)]
        site = build_site(rows, NOW, towns)
        assert site["history"]["Carlow"]["T1"]["events"][0]["ref"] == "CAR00000001"
        assert site["history"]["Kildare"]["T2"]["events"][0]["ref"] == "CAR00000001"

    def test_there_is_no_history_without_a_town_lookup(self):
        assert build_site([_case()], NOW)["history"] == {}


def _bare_site(county="Kildare"):
    """The least a payload can be and still be one write_site can render.

    Fuller than it used to need to be: write_site now also renders a county page,
    which reads the month list and the generation stamp for the sitemap. Still
    hand-built rather than grown from a corpus, because the cases that drive it
    are the empty ones a real build never produces.
    """
    return {
        "generated_iso": "2026-08-06T00:00:00Z",
        "months": [],
        "national": {},
        "top": {},
        "counties": {
            county: {
                "pop": COUNTY_POP[county],
                "mains_km": round(MAINS_KM[county]),
                "last_30": {
                    "supply_notices": 0,
                    "planned": 0,
                    "supply_per_100km": 0.0,
                    "supply_grade": "A",
                },
                "months": {},
                "open": [],
                "open_total": 0,
                "towns": {},
                "resolved": {},
            }
        },
        "history": {},
    }


class TestHistoryShards:
    """The history is 26 files the page loads one at a time, and write_site owns
    the split — so a field added to the history cannot leak into data.js by
    somebody forgetting to pop it."""

    def _write(self, tmp_path, rows=None):
        site = build_site(rows or [_case()], NOW, TOWNS)
        site.pop("recurrence_report")
        return site, write_site(site, tmp_path, TOWNS)

    def test_a_county_slug_is_a_usable_and_unique_filename(self):
        """Every county is one ASCII word today. A future one spelled with a
        space or a fada would silently collide or produce a name the loader
        cannot request, so the assumption is checked rather than trusted."""
        slugs = [county_slug(c) for c in COUNTY_POP]
        assert all(s.isascii() and s.isalpha() and s.islower() for s in slugs)
        assert len(set(slugs)) == len(COUNTY_POP)

    def test_the_files_written_are_data_index_and_one_shard_per_county(self, tmp_path):
        site, sizes = self._write(tmp_path)
        data_bytes, shard_bytes, n_areas = sizes["data.js"], sizes["shards"], sizes["n_areas"]
        assert (tmp_path / "data.js").exists() and (tmp_path / "index.html").exists()
        shards = sorted(p.name for p in (tmp_path / "h").iterdir())
        assert shards == sorted(f"{county_slug(c)}.js" for c in site["counties"])
        assert (data_bytes, n_areas) == (len((tmp_path / "data.js").read_bytes()), 1)
        assert shard_bytes > 0

    def test_a_shard_round_trips_through_json(self, tmp_path):
        self._write(tmp_path)
        body = (tmp_path / "h" / "carlow.js").read_text()
        assert body.startswith("window.UISCE_HISTORY = window.UISCE_HISTORY || {};")
        payload = body.split(" = ", 2)[2].rstrip(";")
        assert json.loads(payload)["T1"]["name"] == "Testtown"

    def test_a_county_with_no_history_still_gets_a_well_formed_shard(self, tmp_path):
        """So the loader never has to tell a 404 apart from a county with nothing
        to show. Every county in a real build has both, so this drives write_site
        directly rather than waiting for a corpus that cannot arise."""
        write_site(_bare_site(), tmp_path, TOWNS)
        body = (tmp_path / "h" / "kildare.js").read_text()
        assert json.loads(body.split(" = ", 2)[2].rstrip(";")) == {}

    def test_the_history_never_reaches_data_js(self, tmp_path):
        """The hard constraint of the whole feature, made mechanical."""
        site, _ = self._write(tmp_path)
        data = (tmp_path / "data.js").read_text()
        assert "history" not in site
        assert "UISCE_HISTORY" not in data
        assert "CAR00000001" not in data

    def test_the_county_breakdown_never_reaches_data_js_either(self, tmp_path):
        """The 2026-09-05 split: towns and resolved are the county view's alone
        and were 78% of the payload the overview loaded."""
        site, _ = self._write(tmp_path)
        data = (tmp_path / "data.js").read_text()
        assert set(site["counties"]["Carlow"]) == {
            "pop",
            "mains_km",
            "last_30",
            "months",
            "open",
            "open_total",
        }
        assert "Testtown" not in data and "towns" not in data and "resolved" not in data
        shard = (tmp_path / "t" / "carlow.js").read_text()
        assert shard.startswith("window.UISCE_COUNTY = window.UISCE_COUNTY || {};")
        county = json.loads(shard.split("=", 2)[2].rstrip(";"))
        assert set(county) == {"towns", "resolved"}
        assert county["towns"]["T1"]["name"] == "Testtown"

    def test_every_county_gets_a_breakdown_shard_including_the_empty_ones(self, tmp_path):
        write_site(_bare_site(), tmp_path, TOWNS)
        shard = (tmp_path / "t" / "kildare.js").read_text()
        assert json.loads(shard.split("=", 2)[2].rstrip(";")) == {"towns": {}, "resolved": {}}

    def test_the_history_entry_carries_what_the_area_view_needs(self, tmp_path):
        site, _ = self._write(tmp_path)
        shard = (tmp_path / "h" / "carlow.js").read_text()
        area = json.loads(shard.split("=", 2)[2].rstrip(";"))["T1"]
        assert (area["name"], area["pop"], area["slug"]) == ("Testtown", 1000, "testtown")

    def test_search_js_maps_each_county_to_its_sorted_names(self, tmp_path):
        """The search index bindSearch fetches on the first keystroke: county ->
        sorted settlement names, counties restricted to the payload's so a pick
        always routes. An area with a page carries its slug, so the hit can be a
        link straight to it."""
        site, _ = self._write(tmp_path)
        body = (tmp_path / "search.js").read_text()
        assert body.startswith("window.UISCE_PLACES = ")
        index = json.loads(body.split(" = ", 1)[1].rstrip(";"))
        assert index == {"Carlow": [["Testtown", "testtown"]]}
        assert set(index) <= set(site["counties"])

    def test_an_area_with_no_page_stays_a_bare_name(self, tmp_path):
        """The slug is the flag as well as the value. An Electoral Division never
        gets a page, and neither does a settlement that has never had a notice —
        both would 404, so both stay county-bound."""
        # SA2 and SA3 sit well away from the test pin, so the case still lands
        # in Testtown and the other two areas stay noticeless
        towns = TownLookup(
            [
                ("SA1", "T1", "Testtown", "Carlow", 52.836, -6.926, 1000),
                ("SA2", "ed:Carlow:Around Testtown", "Around Testtown", "Carlow", 53.5, -7.5, 500),
                ("SA3", "T2", "Quietville", "Carlow", 54.5, -8.5, 500),
            ]
        )
        site = build_site([_case()], NOW, towns)
        site.pop("recurrence_report")
        write_site(site, tmp_path, towns)
        body = (tmp_path / "search.js").read_text()
        index = json.loads(body.split(" = ", 1)[1].rstrip(";"))
        assert index == {"Carlow": ["Around Testtown", "Quietville", ["Testtown", "testtown"]]}
        # every slug emitted has a page on disk behind it
        for entry in index["Carlow"]:
            if not isinstance(entry, str):
                assert (tmp_path / "a" / "carlow" / f"{entry[1]}.html").exists()

    def test_a_town_named_for_its_county_is_indexed_with_its_slug(self, tmp_path):
        """Fourteen settlements share their county's name and each has a page
        of its own. The index carries the town like any other paged area; it is
        statusui's searchHits that keeps its row beside the county's, so a
        `name != county` filter here would hide the page from the box again."""
        towns = TownLookup([("SA1", "T1", "Carlow", "Carlow", 52.836, -6.926, 1000)])
        site = build_site([_case()], NOW, towns)
        site.pop("recurrence_report")
        write_site(site, tmp_path, towns)
        body = (tmp_path / "search.js").read_text()
        index = json.loads(body.split(" = ", 1)[1].rstrip(";"))
        assert index == {"Carlow": [["Carlow", "carlow"]]}
        assert (tmp_path / "a" / "carlow" / "carlow.html").exists()

    def test_an_area_whose_only_notice_is_ahead_is_indexed_with_its_slug(self, tmp_path):
        """No month has reached its notice, so the county breakdown has no row
        for it; its page is built from the history all the same (Laragh, Co.
        Wicklow on the 2026-09-23 release)."""
        site = build_site([_open(start_date="2026-06-20T00:00:00+00:00")], NOW, TOWNS)
        site.pop("recurrence_report")
        assert "T1" not in site["counties"]["Carlow"]["towns"]
        write_site(site, tmp_path, TOWNS)
        body = (tmp_path / "search.js").read_text()
        index = json.loads(body.split(" = ", 1)[1].rstrip(";"))
        assert index == {"Carlow": [["Testtown", "testtown"]]}
        assert (tmp_path / "a" / "carlow" / "testtown.html").exists()


class TestNoticeText:
    """The notice's own wording, on the county page's open rows and nowhere in
    the app payload: it is what tells a reader whether their road is in it."""

    FEED = (
        "<b>**Update 3:08pm 2/9/2026**<br><br>\n\nWorks are now complete.</b><br><br>"
        "Repairs may cause supply disruptions to Rosegreen &amp; Coolmoyne. <br><br>\n"
        "Please note the reference: TIP00119710. <br><br>LA01"
    )

    def test_paragraphs_come_out_plain_and_in_order(self):
        assert notice_paragraphs(self.FEED) == [
            "**Update 3:08pm 2/9/2026**",
            "Works are now complete.",
            "Repairs may cause supply disruptions to Rosegreen & Coolmoyne.",
            "Please note the reference: TIP00119710.",
        ]

    def test_nothing_and_markup_only_give_no_paragraphs(self):
        assert notice_paragraphs(None) == []
        assert notice_paragraphs("<br><br>LA01") == []

    def test_the_county_page_carries_it_only_for_open_notices(self, tmp_path):
        rows = [
            _open(
                id=1,
                reference_num="CAR00000001",
                description="Open <script>x</script> text.<br><br>Second.",
            ),
            _case(
                id=2,
                reference_num="CAR00000002",
                status="Closed",
                description="Closed text nobody needs.",
            ),
        ]
        site = build_site(rows, NOW, TOWNS)
        site.pop("recurrence_report")
        write_site(site, tmp_path, TOWNS)
        assert "notice_text" not in site
        page = (tmp_path / "c" / "carlow.html").read_text()
        block = re.search(r'<section id="open">.*?</section>', page, re.S).group(0)
        assert "<summary>What the notice says</summary><p>Open x text.</p><p>Second.</p>" in block
        assert "<script" not in block
        assert "Closed text nobody needs" not in page
        data = (tmp_path / "data.js").read_text()
        assert "Second." not in data and "nobody needs" not in data

    def test_an_open_row_links_its_reference_on_water_ie(self, tmp_path):
        rows = [
            _open(id=1, reference_num="CAR00000001 ", title="Trailing space"),
            _open(id=2, reference_num="HM1816040926", title="Hand entered"),
            _open(id=3, reference_num=None, title="No reference"),
            _case(id=4, reference_num="CAR00000004", status="Closed", title="Closed"),
        ]
        site = build_site(rows, NOW, TOWNS)
        site.pop("recurrence_report")
        write_site(site, tmp_path, TOWNS)
        page = (tmp_path / "c" / "carlow.html").read_text()
        block = re.search(r'<section id="open">.*?</section>', page, re.S).group(0)
        by_title = {
            re.search(r"<strong>(.*?)</strong>", r).group(1): r
            for r in re.findall(r"<li>.*?</li>", block, re.S)
        }
        link = '· <a href="https://wtr.ie/CAR00000001">CAR00000001</a>'
        assert link in by_title["Trailing space"]
        assert "wtr.ie" not in by_title["Hand entered"]
        assert "wtr.ie" not in by_title["No reference"]
        assert page.count("wtr.ie") == 1

    def test_an_open_notice_not_yet_started_reads_from_not_since(self, tmp_path):
        """The app's openGroups already says "from" past today; the county page
        said "since" a date to come on 38 notices of the 2026-09-23 release."""
        rows = [
            _open(id=1, reference_num="CAR00000001", title="Running"),
            _open(
                id=2,
                reference_num="CAR00000002",
                title="Ahead",
                start_date="2026-05-20T08:00:00+00:00",
            ),
        ]
        site = build_site(rows, NOW, TOWNS)
        site.pop("recurrence_report")
        write_site(site, tmp_path, TOWNS)
        page = (tmp_path / "c" / "carlow.html").read_text()
        block = re.search(r'<section id="open">.*?</section>', page, re.S).group(0)
        when = dict(re.findall(r'<strong>(.*?)</strong>.*?<span class="when">(\w+)', block))
        assert when == {"Running": "since", "Ahead": "from"}

    def test_a_notice_starting_later_on_the_build_day_reads_from(self, tmp_path):
        rows = [_open(title="Later today", start_date="2026-05-10T14:00:00+00:00")]
        site = build_site(rows, NOW + timedelta(hours=6), TOWNS)
        assert site["counties"]["Carlow"]["open"][0]["ahead"] == 1
        site.pop("recurrence_report")
        write_site(site, tmp_path, TOWNS)
        page = (tmp_path / "c" / "carlow.html").read_text()
        assert '<span class="when">from ' in page and '<span class="when">since ' not in page


class TestFeeds:
    """One Atom file nationally and one per county, written from a block that
    write_site pops the way it pops the history: a subscriber gets the newest
    sightings, the app payload gets none of them."""

    def _write(self, tmp_path, rows=None):
        site = build_site(rows or [_case()], NOW, TOWNS)
        site.pop("recurrence_report")
        write_site(site, tmp_path, TOWNS)
        return site

    def _entries(self, path):
        namespaces = {"a": "http://www.w3.org/2005/Atom"}
        return ET.parse(path).getroot().findall("a:entry", namespaces), namespaces

    def test_a_feed_is_written_nationally_and_per_county(self, tmp_path):
        site = self._write(tmp_path)
        assert "feed" not in site
        data = (tmp_path / "data.js").read_text().split("=", 1)[1].rstrip(";")
        assert "feed" not in json.loads(data)
        assert (tmp_path / "feed.xml").exists()
        assert (tmp_path / "feed" / "carlow.xml").exists()

    def test_an_entry_links_to_the_area_page_and_says_what_and_where(self, tmp_path):
        self._write(tmp_path)
        entries, namespaces = self._entries(tmp_path / "feed" / "carlow.xml")
        assert len(entries) == 1
        entry = entries[0]
        assert entry.find("a:title", namespaces).text == "Burst Water Main - Carlow: Testtown"
        assert entry.find("a:link", namespaces).get("href") == f"{BASE_URL}/a/carlow/testtown.html"
        assert entry.find("a:id", namespaces).text == f"{BASE_URL}/n/carlow/CAR00000001"
        summary = entry.find("a:summary", namespaces).text
        assert "Outage · Co. Carlow · Testtown · published 2026-05-01" in summary

    def test_the_sighting_orders_the_feed_and_publication_stands_in_for_it(self, tmp_path):
        rows = [
            _case(id=1, reference_num="CAR00000001", first_seen="2026-07-02T12:00:00+00:00"),
            _case(
                id=2,
                reference_num="CAR00000002",
                first_seen="2026-07-03T12:00:00+00:00",
                start_date="2026-04-25T00:00:00+00:00",
            ),
            _case(
                id=3,
                reference_num="CAR00000003",
                first_seen=None,
                start_date="2026-05-20T00:00:00+00:00",
            ),
        ]
        self._write(tmp_path, rows)
        entries, namespaces = self._entries(tmp_path / "feed.xml")
        assert [e.find("a:updated", namespaces).text for e in entries] == [
            "2026-07-03T12:00:00+00:00",
            "2026-07-02T12:00:00+00:00",
            "2026-05-20T00:00:00+00:00",
        ]

    def test_an_area_without_a_page_falls_back_to_the_county_page(self, tmp_path):
        self._write(tmp_path, [_case(full_lat=53.15, full_lon=-6.8)])
        entries, namespaces = self._entries(tmp_path / "feed.xml")
        assert entries[0].find("a:link", namespaces).get("href") == f"{BASE_URL}/c/carlow.html"

    def test_markup_in_a_title_cannot_break_the_document(self, tmp_path):
        self._write(tmp_path, [_case(title="Burst <b>Main</b> & more - Carlow")])
        entries, namespaces = self._entries(tmp_path / "feed.xml")
        assert entries[0].find("a:title", namespaces).text.startswith("Burst <b>Main</b> & more")

    def test_a_control_character_cannot_break_the_document(self, tmp_path):
        """The feed has emitted \\x02 in a description; one character XML 1.0
        forbids anywhere in an entry makes every reader reject the whole file."""
        self._write(tmp_path, [_case(title="Burst\x02 main\x0b\ufffe - Carlow")])
        entries, namespaces = self._entries(tmp_path / "feed.xml")
        assert entries[0].find("a:title", namespaces).text == "Burst main - Carlow: Testtown"

    def test_an_id_is_the_stripped_reference_and_a_valid_iri(self, tmp_path):
        rows = [
            _case(id=1, reference_num="CAR00000001"),
            _case(id=2, reference_num="CAR00000002 "),
            _case(id=3, reference_num="\xa0CAR00000003"),
            _case(id=4, reference_num="Low Pressure - Dublin"),
            _case(id=5, reference_num=None),
        ]
        self._write(tmp_path, rows)
        entries, namespaces = self._entries(tmp_path / "feed.xml")
        ids = {
            e.find("a:id", namespaces).text.removeprefix(f"{BASE_URL}/n/carlow/") for e in entries
        }
        # unchanged for every reference that was already clean, so no reader
        # sees an old entry as new
        assert ids == {
            "CAR00000001",
            "CAR00000002",
            "CAR00000003",
            "Low%20Pressure%20-%20Dublin",
            "id:5",
        }

    def test_the_pages_point_at_their_feed(self, tmp_path):
        self._write(tmp_path)
        county = (tmp_path / "c" / "carlow.html").read_text()
        assert 'type="application/atom+xml"' in county and 'href="../feed/carlow.xml"' in county
        area = (tmp_path / "a" / "carlow" / "testtown.html").read_text()
        assert 'href="../../feed/carlow.xml"' in area
        assert 'href="feed.xml"' in (tmp_path / "index.html").read_text()


class TestIndexablePages:
    """The site's crawlable surface.

    Before the c/ pages it was two URLs: everything else lived behind a hash
    route, which a search engine does not index. These assert the pages exist,
    carry their county's own content, and are reachable — a page that renders
    empty or duplicates its neighbour is worse than not publishing it, because
    26 near-identical pages is what a search engine demotes as doorway pages.
    """

    def _write(self, tmp_path, rows=None):
        site = build_site(rows or [_case()], NOW, TOWNS)
        site.pop("recurrence_report")
        counties = sorted(site["counties"])
        return counties, write_site(site, tmp_path, TOWNS)

    def test_every_county_gets_a_page_including_the_empty_ones(self, tmp_path):
        counties, sizes = self._write(tmp_path)
        n_pages, county_bytes = sizes["n_county_pages"], sizes["county_pages"]
        written = sorted(p.name for p in (tmp_path / "c").iterdir())
        assert written == sorted(f"{county_slug(c)}.html" for c in counties)
        assert (n_pages, len(written)) == (len(counties), len(counties))
        assert county_bytes > 0

    def test_the_overview_points_a_reader_without_javascript_at_the_county_pages(self, tmp_path):
        counties, _ = self._write(tmp_path)
        page = (tmp_path / "index.html").read_text()
        fallback = re.search(r"<noscript>(.*?)</noscript>", page, re.S).group(1)
        for county in counties:
            assert f'<a href="c/{county_slug(county)}.html">{county}</a>' in fallback
        assert 'href="areas.html"' in fallback
        assert "<!--COUNTY-LINKS-->" not in page

    def test_a_county_page_carries_its_own_areas_and_not_another_county_s(self, tmp_path):
        """The doorway-page failure, made mechanical. The Kildare pin sits on
        the same Small Area as the Carlow one, so only `dominant`'s own-county
        rule keeps Testtown off the Kildare page — which is the case worth
        pinning, since a bug there would put one area on two counties' pages."""
        self._write(
            tmp_path,
            [
                _case(),
                _case(
                    id=2,
                    county="Kildare",
                    reference_num="KIL00000001",
                    title="Burst Water Main - Kildare",
                ),
            ],
        )
        carlow = (tmp_path / "c" / "carlow.html").read_text()
        kildare = (tmp_path / "c" / "kildare.html").read_text()
        assert "Testtown" in carlow
        assert "Testtown" not in kildare
        assert "<h1>Co. Carlow" in carlow and "<h1>Co. Kildare" in kildare
        assert "Burst Water Main - Kildare" in kildare
        assert "Burst Water Main - Kildare" not in carlow

    def test_a_county_page_needs_no_javascript_to_say_anything(self, tmp_path):
        """The whole point of the page. It must not pull the 680 KB payload, and
        it must carry real text rather than a shell for a script to fill."""
        self._write(tmp_path)
        page = (tmp_path / "c" / "carlow.html").read_text()
        assert "data.js" not in page and "UISCE_DATA" not in page
        body = re.sub(r"<(script|style).*?</\1>", "", page, flags=re.S)
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body)).strip()
        assert len(text) > 600, text

    def test_every_page_a_reader_can_land_on_reports_to_analytics(self, tmp_path):
        """A published page that reports nothing cannot tell you whether
        publishing it worked. The hash routes never could report: pushState of a
        fragment leaves the path at /uisce/, so there was no new page for the
        beacon to count — see the note on go() in site.html. Every real URL the
        site serves carries it, which is now the whole indexable surface."""
        counties, _ = self._write(tmp_path)
        beacon = "static.cloudflareinsights.com/beacon.min.js"
        pages = ["index.html", "areas.html"] + [f"c/{county_slug(c)}.html" for c in counties]
        assert [p for p in pages if beacon not in (tmp_path / p).read_text()] == []

    def test_the_county_page_states_the_count_and_no_estimate(self, tmp_path):
        self._write(
            tmp_path,
            [
                _case(
                    county="Dublin",
                    reference_num="DUB00000001",
                    notice_to_end_seconds=3600.0,
                    end_local_time="01:00",
                )
            ],
        )
        page = (tmp_path / "c" / "dublin.html").read_text()
        assert (
            "Over the last 30 days: 1 supply notice, 0 of them planned, too soon for a rate."
        ) in page
        assert "None" not in page
        assert "km of water main, from Uisce Éireann's supply zones" in page
        assert "availability" not in page.lower() and "person-hours" not in page.lower()

    def test_after_the_first_30_days_the_county_page_states_the_letter(self, tmp_path):
        site = build_site(
            [
                _case(
                    county="Dublin",
                    reference_num="DUB00000001",
                    start_date="2026-06-01T00:00:00+00:00",
                )
            ],
            AFTER_MAY,
            TOWNS,
        )
        write_site(site, tmp_path, TOWNS)
        page = (tmp_path / "c" / "dublin.html").read_text()
        assert (
            "Over the last 30 days: grade <strong>A</strong>, 1 supply notice, "
            "0 of them planned, 0.02 per"
        ) in page

    def test_an_empty_county_page_still_renders_and_says_so(self, tmp_path):
        """A county with no notice is a page a search result can still land on,
        so it has to be a document rather than a stack trace."""
        write_site(_bare_site(), tmp_path, TOWNS)
        page = (tmp_path / "c" / "kildare.html").read_text()
        assert "Co. Kildare" in page
        assert "0 Uisce Éireann notices across 0 areas" in page

    def test_the_area_rows_differ_only_by_the_link_prefix(self, tmp_path):
        """The directory and the county page render the same area from the same
        builder, so the two can't drift into disagreeing about a notice count.

        Matched on the whole href rather than on `index.html`, because a row now
        points at a page or at the hash route depending on the area."""
        site = build_site([_case()], NOW, TOWNS)
        county, areas = area_index(site["history"], TOWNS)[0]
        assert _area_items(county, areas, "../") == _area_items(county, areas).replace(
            'href="', 'href="../'
        )

    def test_the_directory_links_to_every_county_page(self, tmp_path):
        """A sitemap is a weak discovery signal; an internal link is the strong
        one, and this is the page that already names every county."""
        counties, _ = self._write(tmp_path)
        areas_page = (tmp_path / "areas.html").read_text()
        for county in counties:
            assert f'href="c/{county_slug(county)}.html"' in areas_page

    def test_the_county_name_the_search_matches_on_stays_bare(self, tmp_path):
        """The directory's search treats a county-name hit as selecting the whole
        section, and it reads this attribute. It used to read the <h2>, which now
        also carries the area count and the county-page link — so a search for
        "page" would have selected all 26 counties."""
        counties, _ = self._write(tmp_path)
        areas_page = (tmp_path / "areas.html").read_text()
        for county in counties:
            assert f'data-county="{county}"' in areas_page
        assert "sec.dataset.county" in areas_page

    def test_the_description_states_the_county_s_record_not_the_page_s_listing(self, tmp_path):
        """A snippet is read alone, in a search result, with the page not yet
        open - so it has to survive being read as a promise. It is cut by width,
        and what survives is the front: the clause naming what the page holds may
        be lost, and the sentence before it must not become false when it is."""
        self._write(tmp_path)
        page = (tmp_path / "c" / "carlow.html").read_text()
        desc = re.search(r'name="description" content="([^"]*)"', page).group(1)
        assert desc.startswith("Co. Carlow: ")
        assert "Month-by-month totals and every notice published" in desc
        head = desc.split(". ")[0]
        assert "most recent" not in head
        assert len(desc) <= 160, len(desc)

    def test_the_description_counts_one_area_as_one_area(self, tmp_path):
        """The fixture puts every notice in a single town."""
        self._write(tmp_path)
        desc = (tmp_path / "c" / "carlow.html").read_text()
        assert "across 1 area -" in desc
        assert "across 1 areas" not in desc

    def test_the_sitemap_lists_every_page_and_nothing_else(self, tmp_path):
        counties, _ = self._write(tmp_path)
        root = ET.fromstring((tmp_path / "sitemap.xml").read_text())
        namespace = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
        locs = [el.text for el in root.iter(f"{namespace}loc")]
        assert locs == [f"{BASE_URL}/", f"{BASE_URL}/areas.html"] + [
            f"{BASE_URL}/c/{county_slug(c)}.html" for c in counties
        ] + [f"{BASE_URL}/a/carlow/testtown.html"]
        # the payload is fetched by the app, never landed on
        assert not any("data.js" in loc or "/h/" in loc for loc in locs)

    def test_robots_points_at_the_sitemap(self, tmp_path):
        self._write(tmp_path)
        assert f"Sitemap: {BASE_URL}/sitemap.xml" in (tmp_path / "robots.txt").read_text()

    def test_every_page_has_exactly_one_self_referential_canonical(self, tmp_path):
        """A canonical pointing at the wrong page is worse than none: it tells a
        search engine to drop the page it is on."""
        counties, _ = self._write(tmp_path)
        expected = {"index.html": f"{BASE_URL}/", "areas.html": f"{BASE_URL}/areas.html"}
        for county in counties:
            slug = county_slug(county)
            expected[f"c/{slug}.html"] = f"{BASE_URL}/c/{slug}.html"
        for rel, want in expected.items():
            found = re.findall(
                r'<link rel="canonical" href="([^"]*)">', (tmp_path / rel).read_text()
            )
            assert found == [want], rel

    def test_no_marker_survives_into_a_published_page(self, tmp_path):
        """A template marker left in the output is invisible in a browser and
        fatal in a search result — an unsubstituted <!--TITLE--> is the tab."""
        counties, _ = self._write(tmp_path)
        pages = ["index.html", "areas.html"] + [f"c/{county_slug(c)}.html" for c in counties]
        for rel in pages:
            text = (tmp_path / rel).read_text()
            assert not re.search(r"<!--(TITLE|DESC|CANONICAL|BODY|AREAS)-->", text), rel


class TestCountyEvents:
    """The county page's own notice list."""

    def test_a_multi_area_event_is_listed_once(self, tmp_path):
        """area_history lists an event under every area its pins were homed to
        and shares one record between them; the county's list is the one place
        that has to collapse them, or 764 events would print twice."""
        record = {"ref": "CAR00000001", "start": "2026-05-01", "title": "t", "sev": "outage"}
        history = {"A": {"name": "A", "events": [record]}, "B": {"name": "B", "events": [record]}}
        assert county_events(history) == [record]

    def test_events_come_back_newest_first(self):
        old = {"ref": "R1", "start": "2026-05-01", "title": "old", "sev": "outage"}
        new = {"ref": "R2", "start": "2026-06-01", "title": "new", "sev": "outage"}
        history = {"A": {"name": "A", "events": [old, new]}}
        assert [e["ref"] for e in county_events(history)] == ["R2", "R1"]


class TestPayloadShape:
    """A key-set snapshot of everything data.js ships.

    A byte-size assertion cannot run in CI — the DB is gitignored — but "no field
    was added to the payload" is what actually needs guarding, and this fails
    loudly on the next well-meaning addition rather than quietly costing 80 KB.
    """

    def _site(self):
        site = build_site([_case()], AFTER_MAY, TOWNS)
        site.pop("recurrence_report")
        site.pop("history")
        site.pop("notice_text")
        site.pop("feed")
        return site

    def test_the_freshness_stamp_follows_the_data_not_the_build_clock(self):
        site = build_site(
            [_case()],
            AFTER_MAY,
            TOWNS,
            data_as_of=datetime(2026, 6, 14, 18, 30, tzinfo=UTC),
        )
        assert site["data_as_of_iso"] == "2026-06-14T18:30:00Z"
        assert site["generated_iso"] == "2026-06-15T00:00:00Z"

    def test_the_freshness_stamp_defaults_to_the_build_clock(self):
        site = self._site()
        assert site["data_as_of_iso"] == site["generated_iso"]

    def test_data_horizon_is_the_latest_sighting(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE cases (id INTEGER PRIMARY KEY, last_seen TEXT)")
        assert data_horizon(conn) is None
        conn.executemany(
            "INSERT INTO cases VALUES (?, ?)",
            [(1, "2026-08-20T21:10:00+00:00"), (2, "2026-08-10T18:09:25+00:00")],
        )
        assert data_horizon(conn) == datetime(2026, 8, 20, 21, 10, tzinfo=UTC)

    def test_the_top_level_keys_are_unchanged(self):
        assert set(self._site()) == {
            "generated",
            "generated_iso",
            "data_as_of_iso",
            "collected_from",
            "months",
            "counties",
            "national",
            "last_30",
            "mains_km",
            "top",
        }

    def test_the_county_keys_are_unchanged(self):
        county = self._site()["counties"]["Carlow"]
        assert set(county) == {
            "pop",
            "mains_km",
            "last_30",
            "open_total",
            "months",
            "open",
            "towns",
            "resolved",
        }
        # "slug" is present exactly when the area has a page: the app cannot
        # derive it, because ui.js's slug() leaves a fada as a dash
        assert set(county["towns"]["T1"]) == {"name", "pop", "months", "slug"}
        # resolved_n because the fixture's event closes by its own completion
        assert set(county["towns"]["T1"]["months"]["2026-05"]) == {"events", "resolved_n"}

    def test_the_county_month_keys_are_unchanged(self):
        month = self._site()["counties"]["Carlow"]["months"]["2026-05"]
        assert set(month) == {
            "days",
            "clear_days",
            "days_elapsed",
            "events",
            "health_n",
            "median_completion_h",
            "completed_n",
            "median_scheduled_h",
            "scheduled_n",
            "no_end_n",
            "health_now",
            "outage_notices",
            "supply_notices",
            "planned",
            "supply_per_100km",
            "supply_grade",
        }

    def test_the_national_month_keys_are_unchanged(self):
        assert set(self._site()["national"]["2026-05"]) == {
            "median_completion_h",
            "completed_n",
            "median_scheduled_h",
            "scheduled_n",
            "no_end_n",
            "supply_notices",
            "planned",
            "supply_per_100km",
        }

    def test_the_top_row_keys_are_unchanged(self):
        """Guards the widening of event_meta to every severity from drifting
        into the published ranking."""
        assert set(self._site()["top"]["2026-05"][0]) == {
            "ref",
            "county",
            "title",
            "hours",
            "start",
            "pins",
            "confirmed",
            "scheduled",
            "area",
        }


# two Small Areas 1.5 km apart in different settlements, so a two-pin event
# published across both is homed to one area per pin — the shape 764 real events
# have, and the one the county breakdown and the history used to disagree about
SPLIT_TOWNS = TownLookup(
    [
        ("SA1", "T1", "Bigtown", "Carlow", 52.836, -6.926, 1000),
        ("SA2", "T2", "Smallville", "Carlow", 52.850, -6.926, 400),
    ]
)


def _split_event():
    """One reference_num published as a pin in each settlement."""
    return [_case(id=1, full_lat=52.836), _case(id=2, full_lat=52.850)]


class TestMultiAreaEvents:
    """An event is listed under every area its pins were homed to.

    The county breakdown homes each *pin*, so a burst published across two
    settlements puts counts and person-hours on both rows. Listing it only under
    the area holding most of its people left 220 of the 1,830 areas in the county
    tables with no history at all — and their pages said no notice had ever been
    published there, directly under the row that had just counted one.
    """

    def _site(self):
        return build_site(_split_event(), NOW, SPLIT_TOWNS)

    def test_every_area_in_the_county_tables_has_a_history(self):
        """The invariant the pin/event mismatch broke, and the reason the area
        directory can link every row it lists."""
        site = self._site()
        listed = set(site["counties"]["Carlow"]["towns"])
        assert listed and listed <= set(site["history"]["Carlow"])

    def test_the_event_appears_in_both_areas(self):
        history = self._site()["history"]["Carlow"]
        assert [e["ref"] for e in history["T1"]["events"]] == ["CAR00000001"]
        assert [e["ref"] for e in history["T2"]["events"]] == ["CAR00000001"]

    def test_both_listings_report_the_whole_event(self):
        history = self._site()["history"]["Carlow"]
        assert history["T1"]["events"][0] is history["T2"]["events"][0]

    def test_a_shared_event_says_how_many_areas_it_is_in(self):
        """Or meeting the same burst on two pages reads as double-counting."""
        assert self._site()["history"]["Carlow"]["T1"]["events"][0]["areas"] == 2

    def test_a_single_area_event_does_not_carry_the_field(self):
        assert "areas" not in _history([_case()])[0]

    def test_the_record_is_built_once_and_shared(self):
        """event_record merges intervals and sums a footprint; doing it again per
        listing would be 1,270 wasted passes and could let the two drift."""
        history = self._site()["history"]["Carlow"]
        assert history["T1"]["events"][0] is history["T2"]["events"][0]

    def test_the_county_still_counts_the_event_once(self):
        """The duplication is in the histories only — it must not reach the
        county's own arithmetic, which dedupes by reference_num."""
        month = self._site()["counties"]["Carlow"]["months"]["2026-05"]
        assert month["events"]["outage"] == 1


class TestAreaIndex:
    """The directory page's rows: every area with a notice, county by county."""

    def _index(self):
        site = build_site(_split_event(), NOW, SPLIT_TOWNS)
        return area_index(site["history"], SPLIT_TOWNS)

    def test_counties_and_areas_come_out_sorted(self):
        [(county, areas)] = self._index()
        assert county == "Carlow"
        assert [name for _, name, _, _ in areas] == ["Bigtown", "Smallville"]

    def test_each_area_carries_its_population_and_notice_count(self):
        [(_, areas)] = self._index()
        assert areas[0] == ("T1", "Bigtown", 1000, 1)
        assert areas[1] == ("T2", "Smallville", 400, 1)

    def test_the_count_is_the_length_of_the_history_not_a_month_sum(self):
        """An event spanning a month boundary is deliberately counted in both
        months, so summing the county payload's month rows would overstate."""
        rows = [
            _case(
                start_date="2026-05-31T12:00:00+00:00",
                notice_to_end_seconds=48 * 3600,
                end_local_date="2026-06-02",
            )
        ]
        site = build_site(rows, datetime(2026, 7, 5, tzinfo=UTC), TOWNS)
        months = site["counties"]["Carlow"]["towns"]["T1"]["months"]
        assert sum(m["events"]["outage"] for m in months.values()) == 2  # the trap
        [(_, areas)] = area_index(site["history"], TOWNS)
        assert areas[0][3] == 1  # the truth

    def test_an_unplaced_bucket_is_labelled_and_has_no_population(self):
        towns = TownLookup([("SA1", "T1", "Blessington", "Wicklow", 52.836, -6.926, 1000)])
        site = build_site([_case()], NOW, towns)
        [(_, areas)] = area_index(site["history"], towns)
        assert areas == [(UNPLACED, UNPLACED_LABEL, None, 1)]


class TestAreaIndexHtml:
    """Links out of the directory have to survive area codes that are not
    URL-safe: 31 contain a slash, 2,808 a colon, 15 an apostrophe, 4 are
    non-ASCII. A slash left unescaped breaks the route's county capture."""

    def _links(self, code, name="X"):
        index = [("Cork", [(code, name, 100, 1)])]
        return _area_index_html(index)

    def test_a_slash_in_a_code_is_escaped(self):
        html = self._links("ed:Cork:Whiddy/Bantry Rural")
        assert "index.html#area/Cork/ed%3ACork%3AWhiddy%2FBantry%20Rural" in html
        assert "Whiddy/Bantry" not in html  # no raw slash reaches the href

    def test_an_apostrophe_and_a_fada_are_escaped(self):
        """Only areas without a page still go through the hash route, so the
        encoding that matters is an ED's."""
        assert "O%27Briensbridge" in self._links("ed:Clare:O'Briensbridge")
        assert "ed%3AGalway%3AAn%20Sp%C3%ADd%C3%A9al" in self._links("ed:Galway:An Spídéal")

    def test_an_area_with_a_page_is_linked_to_it_and_not_to_the_hash(self):
        """The county-and-name slug, not the code: a code is not a filename."""
        html = self._links("02341-Dún Laoghaire", name="Dún Laoghaire")
        assert 'href="a/cork/dun-laoghaire.html"' in html
        assert "index.html#area" not in html

    def test_an_area_name_is_html_escaped(self):
        assert "&amp;" in self._links("T1", name="Ballymore & Kill")

    def test_there_is_one_section_and_one_nav_link_per_county(self):
        html = _area_index_html([("Cork", [("T1", "A", 1, 1)]), ("Louth", [("T2", "B", 1, 1)])])
        assert html.count("<section") == 2
        assert 'href="#c-cork"' in html and 'id="c-louth"' in html


class TestReleaseDb:
    """The site builds from whichever release is current, and a release can
    predate a column: the data build migrates the DB and republishes it, but a
    UI push in between reads the old one. read_cases carries the local copy
    forward before the SELECT names the new column."""

    def _v3_db(self, path):
        _cases_db(path, version=3)
        with sqlite3.connect(path) as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(cases)")}
            assert "vanished_at" not in cols
            row = {k: v for k, v in _case().items() if k in cols}
            conn.execute(
                f"INSERT INTO cases ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                list(row.values()),
            )
            conn.execute(
                "CREATE TABLE inferred_cases (case_id, notice_to_end_seconds, "
                "end_input_start_date, end_source, end_local_date, end_local_time, "
                "end_recurrence, end_window_open, "
                "end_window_close, end_window_first_date)"
            )

    def test_a_release_from_before_the_last_column_still_builds(self, tmp_path):
        path = tmp_path / "uisce.db"
        self._v3_db(path)
        with sqlite3.connect(path) as conn:
            with pytest.raises(sqlite3.OperationalError, match="vanished_at"):
                select_cases(conn)
        rows, horizon = read_cases(path)
        assert [r["reference_num"] for r in rows] == ["CAR00000001"]
        assert rows[0]["vanished_at"] is None
        with sqlite3.connect(path) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


class TestDisplayCopy:
    def test_the_open_column_counts_what_the_open_list_does(self):
        """The number under it is Case.is_open's, not the feed's status."""
        title = re.search(r'<th title="([^"]*)">Open</th>', APP).group(1)
        assert "own text already reports the works complete" in title
        assert "after 14 days with no lift" in title
        assert title in re.search(r'const OPEN_NOTE = "([^"]*)"', APP).group(1).replace(
            " right now", ""
        )

    def test_an_unlifted_health_notice_is_not_said_to_be_withdrawn(self):
        badge = _app_fn("endBadge")
        assert badge.index("if (record.health)") < badge.index("withdrawn without")

    def test_a_notice_with_no_end_is_still_counted(self):
        badge = _app_fn("endBadge")
        assert "It is counted as an incident but adds no disruption time." not in badge
        assert "It is still counted as a notice." in badge


class TestExpectedBack:
    """An open notice that states an end carries it, and every open list prints it."""

    def _back(self, rows, now=NOW):
        county = build_site(rows, now, TOWNS)["counties"]["Carlow"]
        return [o.get("back") for o in county["open"]]

    def test_a_stated_end_rides_on_the_open_entry_in_irish_time(self):
        row = _open(
            end_source="scheduled_end_with_time",
            notice_to_end_seconds=1011600.0,
            end_local_date="2026-05-12",
            end_local_time="18:00",
        )
        assert self._back([row]) == ["2026-05-12T18:00"]

    def test_a_date_alone_is_carried_as_a_date(self):
        row = _open(
            end_source="scheduled_end_date_only",
            notice_to_end_seconds=1033200.0,
            end_local_date="2026-05-12",
        )
        assert self._back([row]) == ["2026-05-12"]

    def test_a_notice_with_no_end_carries_none(self):
        assert self._back([_open()]) == [None]

    def test_a_repeating_window_carries_none(self):
        assert self._back([_recurring(status="Open")], datetime(2026, 5, 5, tzinfo=UTC)) == [None]

    def test_the_latest_end_any_open_pin_states_wins(self):
        """A date alone is the end of that day, so it outlasts a time on it."""
        rows = [
            _open(
                id=1,
                end_source="scheduled_end_with_time",
                notice_to_end_seconds=1011600.0,
                end_local_date="2026-05-12",
                end_local_time="18:00",
            ),
            _open(
                id=2,
                end_source="scheduled_end_date_only",
                notice_to_end_seconds=1033200.0,
                end_local_date="2026-05-12",
            ),
        ]
        assert self._back(rows) == ["2026-05-12"]

    def test_an_open_pin_stating_no_end_withholds_the_event_s(self):
        rows = [
            _open(
                id=1,
                end_source="scheduled_end_with_time",
                notice_to_end_seconds=1011600.0,
                end_local_date="2026-05-12",
                end_local_time="18:00",
            ),
            _open(id=2),
        ]
        assert self._back(rows) == [None]
        assert self._back(rows[::-1]) == [None]

    def test_the_back_key_reads_a_date_as_the_end_of_it(self):
        assert back_key("2026-05-12") > back_key("2026-05-12T23:59") > back_key("")

    def test_the_county_page_says_when_supply_is_expected_back(self, tmp_path):
        rows = [
            _open(
                end_source="scheduled_end_with_time",
                notice_to_end_seconds=1011600.0,
                end_local_date="2026-05-12",
                end_local_time="18:00",
            )
        ]
        site = build_site(rows, NOW, TOWNS)
        write_site(site, tmp_path, TOWNS)
        assert "expected back by " in (tmp_path / "c" / "carlow.html").read_text()

    def test_a_static_page_built_after_the_end_says_it_was_expected(self):
        assert _back_text("2026-05-12T09:00", "2026-05-12T17:23").startswith("was expected")
        assert _back_text("2026-05-12T18:00", "2026-05-12T17:23").startswith("expected back")
        assert _back_text("2026-05-12", "2026-05-12T23:59").startswith("expected back by")

    def test_the_app_prints_it_on_every_open_list(self):
        assert "notice.back ? ` · ${backText(notice.back, now)}`" in _app_fn("openGroups")
        assert 'timeZone: "Europe/Dublin"' in _app_fn("irishNow")


class TestThePagesSayTheCount:
    """Session 3 of the simplification plan: no page carries the retired estimate."""

    def test_no_built_page_mentions_availability_or_the_radius(self, tmp_path):
        rows = [
            _case(),
            _open(
                id=2,
                reference_num="CAR2",
                end_source="scheduled_end_with_time",
                notice_to_end_seconds=1011600.0,
                end_local_date="2026-05-12",
                end_local_time="18:00",
            ),
        ]
        from test_zone_pages import _write_zoned  # it imports this module

        _write_zoned(tmp_path, rows)
        pages = list(tmp_path.glob("*.html")) + list(tmp_path.glob("[caz]/**/*.html"))
        assert {"zones.html", "testzone.html"} <= {p.name for p in pages}
        for page in pages:
            text = page.read_text().lower()
            for word in ("availability", "person-hours", "500 m", "500&nbsp;m"):
                assert word not in text, (page.name, word)

    def test_the_newest_month_reads_the_last_30_days_and_no_other_does(self):
        assert "month.supply_per_100km == null && isLatest()" in _app_fn("onLast30")
        assert "onLast30(month) ? countyData.last_30 : month" in _app_fn("figures")
        for view in ("renderOverview", "renderCounty"):
            assert "figures(countyData, " in _app_fn(view)
            assert "m.supply_grade" not in _app_fn(view)

    def test_the_letter_is_said_to_count_supply_notices(self, tmp_path):
        assert "graded on supply notices" in _app_fn("basisNote")
        assert "Supply notices published per 100&nbsp;km" in APP
        for view in ("renderOverview", "renderCounty"):
            assert "stats.supply_grade" in _app_fn(view) and "stats.supply_per_100km" in _app_fn(
                view
            )
            assert "outage notices per 100" not in _app_fn(view)
        write_site(build_site([_case()], AFTER_MAY, TOWNS), tmp_path, TOWNS)
        county = (tmp_path / "c" / "carlow.html").read_text()
        assert "Supply notices per 100 km" in county
        assert "outage notices published per 100" not in county.lower()

    def test_the_top_ten_ranks_on_hours_and_prints_no_headcount(self):
        top = _app_fn("renderTop")
        assert "topHours(record)" in top and "endBadge(record, false)" in top
        for word in ("person_h", "people", "fmtPersonH"):
            assert word not in top
        assert 'location.hash === "#top"' in APP

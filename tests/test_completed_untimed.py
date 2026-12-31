"""A notice whose text reports the works complete at a time before its own start.

The feed re-stamps start_date in place, so the span is refused. The
completion was still reported, and the site must not say otherwise.
"""

import json

import pytest
from test_site import AFTER_MAY, NOW, TOWNS, _app_fn, _case, _open, _run_node, _scheduled, needs_node

from uisce.site import _events_html, build_site


def _completed_untimed(**overrides):
    base = {
        "start_date": "2026-05-09T00:00:00+00:00",
        "notice_to_end_seconds": None,
        "end_source": "completion_update",
        "end_local_date": "2026-05-05",
        "end_local_time": "12:00",
    }
    return _case(**(base | overrides))


def _built(*rows):
    site = build_site(list(rows), NOW, TOWNS)
    (event,) = site["history"]["Carlow"]["T1"]["events"]
    return site["counties"]["Carlow"]["months"]["2026-05"], event


def test_it_is_counted_apart_from_a_notice_that_reported_no_end():
    month, event = _built(_completed_untimed())
    assert (month["completed_untimed_n"], month["no_end_n"], month["completed_n"]) == (1, 0, 0)
    assert event["completed_untimed"] == 1
    assert not {"hours", "confirmed", "scheduled"} & set(event)


def test_a_notice_that_reported_no_end_is_not_one():
    month, event = _built(_open(status="Closed"))
    assert (month["completed_untimed_n"], month["no_end_n"]) == (0, 1)
    assert "completed_untimed" not in event


def test_a_scheduled_end_before_the_start_is_not_a_reported_completion():
    month, event = _built(_completed_untimed(end_source="scheduled_end_with_time"))
    assert (month["completed_untimed_n"], month["no_end_n"]) == (0, 1)
    assert "completed_untimed" not in event


def test_a_sibling_pin_with_a_usable_start_keeps_the_event_measured():
    month, _ = _built(_case(id=1), _completed_untimed(id=2))
    assert (month["completed_untimed_n"], month["completed_n"]) == (0, 1)


def test_the_static_pages_say_the_works_were_reported_complete():
    _, event = _built(_completed_untimed())
    event.pop("closed", None)
    page = _events_html([event], "2026-05-10")
    assert "reported complete" in page and "no end reported" not in page


def test_one_pin_reporting_does_not_speak_for_the_other():
    _, event = _built(_open(id=1, status="Closed"), _completed_untimed(id=2))
    event.pop("closed", None)
    assert "1 of 2 reported complete" in _events_html([event], "2026-05-10")


@needs_node
@pytest.mark.parametrize(
    ("rows", "badge"),
    [
        ([_completed_untimed()], "reported complete"),
        ([_open(status="Closed")], "withdrawn without a completion update"),
        ([_scheduled(id=1), _completed_untimed(id=2)], "partly confirmed - 1 of 2 notices reported complete"),
        ([_case(id=1), _case(id=2)], "completion confirmed"),
        ([_open(id=1, status="Closed"), _case(id=2)], "partly confirmed - 1 of 2 notices reported complete"),
        (
            [_open(id=1, status="Closed"), _completed_untimed(id=2)],
            "partly confirmed - 1 of 2 notices reported complete",
        ),
    ],
)
def test_the_badge_says_what_was_reported(rows, badge):
    _, event = _built(*rows)
    program = f"{_app_fn('endBadge')}\n}}\nconsole.log(endBadge({json.dumps(event)}, false))"
    assert f">{badge}</span>" in _run_node(program)


@needs_node
def test_the_ten_longest_count_a_completion_with_no_usable_start_as_reported():
    [row] = build_site([_case(id=1), _completed_untimed(id=2)], AFTER_MAY, TOWNS)["top"]["2026-05"]
    program = f"{_app_fn('endBadge')}\n}}\nconsole.log(endBadge({json.dumps(row)}, false))"
    assert ">completion confirmed</span>" in _run_node(program)


@needs_node
def test_the_badge_reads_a_cached_shard_from_before_the_rename():
    _, event = _built(_open(id=1, status="Closed"), _completed_untimed(id=2))
    event["start_lost"] = event.pop("completed_untimed")
    program = f"{_app_fn('endBadge')}\n}}\nconsole.log(endBadge({json.dumps(event)}, false))"
    assert "1 of 2 notices reported complete" in _run_node(program)


def test_a_page_loaded_before_the_rename_still_finds_the_count_under_its_old_key():
    month, event = _built(_completed_untimed())
    [row] = build_site([_case(id=1), _completed_untimed(id=2)], AFTER_MAY, TOWNS)["top"]["2026-05"]
    assert month["start_lost_n"] == month["completed_untimed_n"] == 1
    assert event["start_lost"] == event["completed_untimed"] == 1
    assert row["start_lost"] == row["completed_untimed"] == 1

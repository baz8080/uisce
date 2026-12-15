from uisce.eval_rules_shadow import compare, fields_of


def llm(source="scheduled_end_with_time", date="2026-05-09", time="18:00", recurrence="none"):
    return {"end_source": source, "local_date": date, "local_time": time, "recurrence": recurrence}


def rules(source="scheduled_end_with_time", date="2026-05-09", time="18:00"):
    return {"end_source": source, "local_date": date, "local_time": time}


def window(open_time="22:00", close_time="18:00", first_date="2026-05-02"):
    return {
        "recurrence": "daily",
        "window_open": open_time,
        "window_close": close_time,
        "window_first_date": first_date,
    }


def test_abstain_when_rules_return_none():
    assert compare(llm(), None) == "abstain"


def test_agree_on_identical_fields():
    assert compare(llm(), rules()) == "agree"


def test_disagree_on_any_field():
    assert compare(llm(), rules(time="18:30")) == "disagree"
    assert compare(llm(), rules(date="2026-05-10")) == "disagree"
    assert compare(llm(), rules(source="completion_update")) == "disagree"


def test_a_window_only_one_side_reports_is_not_agreement():
    assert compare(llm() | window(), rules()) == "recurrence"
    assert compare(llm(), rules() | window()) == "recurrence"


def test_the_same_window_agrees_and_a_different_one_does_not():
    assert compare(llm() | window(), rules() | window()) == "agree"
    assert compare(llm() | window(), rules() | window(open_time="21:00")) == "recurrence"
    assert compare(llm() | window(), rules(date="2026-05-10") | window()) == "disagree"


def test_times_compare_at_minute_precision():
    assert fields_of(llm(time="18:00:00")) == fields_of(rules(time="18:00"))

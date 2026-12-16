import json
import sqlite3

import pytest

from uisce import inference
from uisce.config import LIFT_CATEGORIES
from uisce.inference import (
    MODEL_NAME,
    PROMPT_VERSION,
    build_record,
    get_cases_needing_inference,
    get_last_hash_by_case_id,
    hash_description,
    parse_response,
)
from uisce.rules import RULES_VERSION


def write_jsonl(path, records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


class TestGetLastHashByCaseId:
    def test_missing_file_means_nothing_inferred(self, tmp_path):
        assert get_last_hash_by_case_id(tmp_path / "nope.jsonl") == {}

    def test_latest_record_wins_per_case(self, tmp_path):
        jsonl = tmp_path / "inferred.jsonl"

        def record(case_id, inferred_at, description_hash):
            return {
                "case_id": case_id,
                "inferred_at": inferred_at,
                "description_hash": description_hash,
                "prompt_version": PROMPT_VERSION,
                "model": MODEL_NAME,
            }

        write_jsonl(
            jsonl,
            [
                record(1, "2026-06-01T00:00:00+00:00", "old"),
                record(1, "2026-07-01T00:00:00+00:00", "new"),
                record(2, "2026-06-01T00:00:00+00:00", "only"),
            ],
        )
        assert get_last_hash_by_case_id(jsonl) == {
            1: ("new", PROMPT_VERSION, MODEL_NAME),
            2: ("only", PROMPT_VERSION, MODEL_NAME),
        }

    def test_blank_lines_are_skipped(self, tmp_path):
        jsonl = tmp_path / "inferred.jsonl"
        record = {
            "case_id": 1,
            "inferred_at": "2026-06-01T00:00:00+00:00",
            "description_hash": "h",
            "prompt_version": PROMPT_VERSION,
            "model": MODEL_NAME,
        }
        jsonl.write_text("\n" + json.dumps(record) + "\n\n")
        assert get_last_hash_by_case_id(jsonl) == {1: ("h", PROMPT_VERSION, MODEL_NAME)}

    def test_records_predating_prompt_version_read_as_none(self, tmp_path):
        jsonl = tmp_path / "inferred.jsonl"
        write_jsonl(
            jsonl,
            [{"case_id": 1, "inferred_at": "2026-06-01T00:00:00+00:00", "description_hash": "h"}],
        )
        assert get_last_hash_by_case_id(jsonl) == {1: ("h", None, None)}


def create_cases(conn, rows):
    """Rows are (id, start_date, description) with an optional work_category."""
    conn.execute("CREATE TABLE cases (id INTEGER PRIMARY KEY, start_date TEXT, description TEXT, work_category TEXT)")
    for case_id, start_date, description, *category in rows:
        conn.execute("INSERT INTO cases VALUES (?, ?, ?, ?)", (case_id, start_date, description, *(category or [None])))


class TestGetCasesNeedingInference:
    def _make_db(self, tmp_path, rows):
        db = tmp_path / "test.db"
        conn = sqlite3.connect(db)
        create_cases(conn, rows)
        conn.commit()
        conn.close()
        return db

    def test_selects_new_and_changed_skips_unchanged_and_null(self, tmp_path):
        db = self._make_db(
            tmp_path,
            [
                (1, "2026-06-01", "unchanged text"),
                (2, "2026-06-01", "changed text"),
                (3, "2026-06-01", "never inferred"),
                (4, "2026-06-01", None),
            ],
        )
        last_state = {
            1: (hash_description("unchanged text"), PROMPT_VERSION, MODEL_NAME),
            2: (hash_description("previous version of text"), PROMPT_VERSION, MODEL_NAME),
        }

        cases = get_cases_needing_inference(db, last_state)

        assert [c["id"] for c in cases] == [2, 3]

    def test_prompt_version_bump_reinfers_unchanged_descriptions(self, tmp_path):
        """A prompt edit must re-infer the corpus; keying on the hash alone re-inferred nothing."""
        db = self._make_db(tmp_path, [(1, "2026-06-01", "unchanged text")])
        stale = {1: (hash_description("unchanged text"), PROMPT_VERSION - 1, MODEL_NAME)}

        assert [c["id"] for c in get_cases_needing_inference(db, stale)] == [1]

    def test_rules_version_bump_reselects_only_rules_cases(self, tmp_path):
        """Bumping RULES_VERSION re-runs the rules-produced cases and leaves the
        LLM's alone — the model in the record is part of the staleness key."""
        db = self._make_db(
            tmp_path,
            [(1, "2026-06-01", "rules text"), (2, "2026-06-01", "llm text")],
        )
        state = {
            1: (hash_description("rules text"), PROMPT_VERSION, "rules-v0"),
            2: (hash_description("llm text"), PROMPT_VERSION, MODEL_NAME),
        }

        assert [c["id"] for c in get_cases_needing_inference(db, state)] == [1]

    def test_current_rules_records_are_current(self, tmp_path):
        db = self._make_db(tmp_path, [(1, "2026-06-01", "rules text")])
        state = {1: (hash_description("rules text"), PROMPT_VERSION, RULES_VERSION)}

        assert get_cases_needing_inference(db, state) == []

    def test_force_reinfers_everything(self, tmp_path):
        db = self._make_db(tmp_path, [(1, "2026-06-01", "unchanged text")])
        current = {1: (hash_description("unchanged text"), PROMPT_VERSION, MODEL_NAME)}

        assert get_cases_needing_inference(db, current) == []
        assert [c["id"] for c in get_cases_needing_inference(db, current, force=True)] == [1]

    @pytest.mark.parametrize("category", sorted(LIFT_CATEGORIES))
    def test_a_lift_is_never_selected(self, tmp_path, category):
        db = self._make_db(
            tmp_path,
            [(1, "2026-06-01", "lifted", category), (2, "2026-06-01", "issued", "burst_main")],
        )

        assert [c["id"] for c in get_cases_needing_inference(db, {})] == [2]
        assert [c["id"] for c in get_cases_needing_inference(db, {}, force=True)] == [2]


def test_build_record_shape():
    result = {
        "notes": "found it",
        "end_source": "completion_update",
        "local_date": "2026-04-28",
        "local_time": "16:13",
        "recurrence": "none",
        "window_open": None,
        "window_close": None,
        "window_first_date": None,
    }
    record = build_record(7, "desc text", "2026-04-28T00:00:00+00:00", result, inferred_at="2026-05-01T00:00:00+00:00")

    assert record == {
        "case_id": 7,
        "description_hash": hash_description("desc text"),
        "start_date": "2026-04-28T00:00:00+00:00",
        "model": MODEL_NAME,
        "prompt_version": PROMPT_VERSION,
        "notes": "found it",
        "end_source": "completion_update",
        "local_date": "2026-04-28",
        "local_time": "16:13",
        "recurrence": "none",
        "window_open": None,
        "window_close": None,
        "window_first_date": None,
        "inferred_at": "2026-05-01T00:00:00+00:00",
    }


def test_build_record_stamps_the_extractor_that_answered():
    record = build_record(
        7,
        "desc",
        "2026-04-28T00:00:00+00:00",
        {"end_source": "completion_update"},
        model=RULES_VERSION,
    )

    assert record["model"] == RULES_VERSION
    # prompt_version is stamped regardless: it names the semantics the rules
    # mirror, and it keeps the PROMPT_VERSION-bump re-run covering everything.
    assert record["prompt_version"] == PROMPT_VERSION


def test_a_model_reply_missing_the_window_fields_still_builds_a_record():
    """The v3 fields are read with .get(), so a reply that omits them — an older
    model, a truncated response — yields NULLs rather than crashing the run. NULL
    recurrence reads as "not recurring" and the case behaves as it always did."""
    record = build_record(7, "desc", "2026-04-28T00:00:00+00:00", {"end_source": "not_found"})

    assert record["recurrence"] is None
    assert record["window_open"] is None


class TestHybridRun:
    """run() is rules first, LLM fallback (notes/rules-vs-llm-end-times.md)."""

    TEMPLATED = (
        "**Update 10:15am 18/05/2026** Works are now complete and supply "
        "should have returned to all the affected areas."
    )
    UNTEMPLATED = "Supply is expected to return this afternoon."

    def _wire(self, tmp_path, monkeypatch, rows):
        db = tmp_path / "test.db"
        conn = sqlite3.connect(db)
        create_cases(conn, rows)
        conn.commit()
        conn.close()
        jsonl = tmp_path / "inferred.jsonl"
        monkeypatch.setattr(inference, "DB_PATH", db)
        monkeypatch.setattr(inference, "JSONL_PATH", jsonl)
        return jsonl

    def test_rules_covered_run_never_touches_the_llm(self, tmp_path, monkeypatch):
        jsonl = self._wire(tmp_path, monkeypatch, [(1, "2026-05-18T08:00:00+00:00", self.TEMPLATED)])

        def no_session():
            raise AssertionError("a fully rules-covered run must not open a session")

        monkeypatch.setattr(inference, "make_session", no_session)
        inference.run([])

        [record] = [json.loads(line) for line in jsonl.read_text().splitlines()]
        assert record["model"] == RULES_VERSION
        assert record["prompt_version"] == PROMPT_VERSION
        assert record["end_source"] == "completion_update"
        assert (record["local_date"], record["local_time"]) == ("2026-05-18", "10:15")

    def test_rules_only_skips_abstentions_without_touching_the_llm(self, tmp_path, monkeypatch, capsys):
        jsonl = self._wire(
            tmp_path,
            monkeypatch,
            [
                (1, "2026-05-18T08:00:00+00:00", self.TEMPLATED),
                (2, "2026-05-18T08:00:00+00:00", self.UNTEMPLATED),
            ],
        )

        def no_session():
            raise AssertionError("--rules-only must never open a session")

        monkeypatch.setattr(inference, "make_session", no_session)
        inference.run(["--rules-only"])

        [record] = [json.loads(line) for line in jsonl.read_text().splitlines()]
        assert (record["case_id"], record["model"]) == (1, RULES_VERSION)
        assert "1 left for the LLM" in capsys.readouterr().out

    def test_abstention_falls_back_to_the_llm(self, tmp_path, monkeypatch):
        jsonl = self._wire(tmp_path, monkeypatch, [(1, "2026-05-18T08:00:00+00:00", self.UNTEMPLATED)])
        monkeypatch.setattr(inference, "make_session", lambda: object())
        monkeypatch.setattr(
            inference,
            "call_llm",
            lambda session, start_date, description: '{"end_source": "not_found"}',
        )
        inference.run([])

        [record] = [json.loads(line) for line in jsonl.read_text().splitlines()]
        assert record["model"] == MODEL_NAME
        assert record["end_source"] == "not_found"

    def test_count_prints_what_waits_and_writes_nothing(self, tmp_path, monkeypatch, capsys):
        jsonl = self._wire(
            tmp_path,
            monkeypatch,
            [
                (1, "2026-05-18T08:00:00+00:00", self.TEMPLATED),
                (2, "2026-05-18T08:00:00+00:00", self.UNTEMPLATED),
            ],
        )

        assert inference.run(["--count"]) == 0
        assert capsys.readouterr().out.strip() == "2"
        assert not jsonl.exists()

    def test_a_failed_case_is_counted_and_the_run_exits_non_zero(self, tmp_path, monkeypatch, capsys):
        jsonl = self._wire(tmp_path, monkeypatch, [(1, "2026-05-18T08:00:00+00:00", self.UNTEMPLATED)])
        monkeypatch.setattr(inference, "make_session", lambda: object())

        def failing_llm(session, start_date, description):
            raise ValueError("response truncated")

        monkeypatch.setattr(inference, "call_llm", failing_llm)

        assert inference.run([]) == 1
        assert "1 failed" in capsys.readouterr().out
        assert jsonl.read_text() == ""

    def test_an_unreadable_llm_value_fails_the_case_and_writes_nothing(self, tmp_path, monkeypatch, capsys):
        jsonl = self._wire(tmp_path, monkeypatch, [(1, "2026-05-18T08:00:00+00:00", self.UNTEMPLATED)])
        monkeypatch.setattr(inference, "make_session", lambda: object())
        monkeypatch.setattr(
            inference,
            "call_llm",
            lambda session, start_date, description: json.dumps(
                {
                    "end_source": "scheduled_end_with_time",
                    "local_date": "2026-05-18",
                    "local_time": "5pm",
                }
            ),
        )

        # failing, not a silent not_found: the case keeps its previous record
        assert inference.run([]) == 1
        assert "1 failed" in capsys.readouterr().out
        assert jsonl.read_text() == ""

    def test_a_clean_run_exits_zero(self, tmp_path, monkeypatch):
        self._wire(tmp_path, monkeypatch, [(1, "2026-05-18T08:00:00+00:00", self.TEMPLATED)])
        assert inference.run([]) == 0

    def test_a_run_after_a_torn_write_starts_its_record_on_a_line_of_its_own(self, tmp_path, monkeypatch, capsys):
        jsonl = self._wire(tmp_path, monkeypatch, [(1, "2026-05-18T08:00:00+00:00", self.TEMPLATED)])
        jsonl.write_text('{"case_id": 1, "no')
        assert inference.run([]) == 0
        torn, written = jsonl.read_text().splitlines()
        assert torn == '{"case_id": 1, "no'
        assert json.loads(written)["case_id"] == 1
        assert "skipped 1 torn line(s), first at line 1" in capsys.readouterr().out

    def test_multi_pin_dedupe_still_extracts_once(self, tmp_path, monkeypatch):
        jsonl = self._wire(
            tmp_path,
            monkeypatch,
            [
                (1, "2026-05-18T08:00:00+00:00", self.UNTEMPLATED),
                (2, "2026-05-18T08:00:00+00:00", self.UNTEMPLATED),
            ],
        )
        calls = []
        monkeypatch.setattr(inference, "make_session", lambda: object())

        def counting_llm(session, start_date, description):
            calls.append(description)
            return '{"end_source": "not_found"}'

        monkeypatch.setattr(inference, "call_llm", counting_llm)
        inference.run([])

        records = [json.loads(line) for line in jsonl.read_text().splitlines()]
        assert [r["case_id"] for r in records] == [1, 2]
        assert len(calls) == 1


class TestCallLlm:
    class FakeSession:
        def __init__(self, body):
            self.body = body

        def post(self, url, json, timeout):
            body = self.body

            class Response:
                def raise_for_status(self):
                    pass

                def json(self):
                    return body

            return Response()

    def _body(self, finish_reason, content):
        return {
            "choices": [{"finish_reason": finish_reason, "message": {"content": content}}],
            "usage": {"prompt_tokens": 4018, "completion_tokens": 78},
        }

    def test_returns_the_content_when_the_model_stopped_on_its_own(self):
        session = self.FakeSession(self._body("stop", '{"end_source": "not_found"}'))
        assert inference.call_llm(session, "2026-05-18T08:00:00+00:00", "notice") == ('{"end_source": "not_found"}')

    def test_truncation_is_named_rather_than_left_to_json(self):
        session = self.FakeSession(self._body("length", '{"notes":"half a sen'))
        with pytest.raises(ValueError, match="truncated"):
            inference.call_llm(session, "2026-05-18T08:00:00+00:00", "notice")


class TestParseResponse:
    def test_parses_object(self):
        assert parse_response('{"end_source": "not_found"}') == {"end_source": "not_found"}

    @pytest.mark.parametrize("bad", ["null", "[1, 2]", '"just a string"'])
    def test_rejects_non_object_json(self, bad):
        with pytest.raises(ValueError):
            parse_response(bad)

    def test_rejects_markdown_fences(self):
        with pytest.raises(json.JSONDecodeError):
            parse_response('```json\n{"end_source": "not_found"}\n```')

    def test_accepts_well_formed_values_and_nulls(self):
        reply = {
            "end_source": "scheduled_end_with_time",
            "local_date": "2026-05-18",
            "local_time": "23:59",
            "recurrence": "daily",
            "window_open": "22:00",
            "window_close": "07:00",
            "window_first_date": "2026-05-10",
        }
        assert parse_response(json.dumps(reply)) == reply
        assert (
            parse_response(json.dumps({"end_source": "not_found", "local_date": None, "local_time": None}))[
                "local_date"
            ]
            is None
        )

    @pytest.mark.parametrize(
        "field, value, read_as",
        [
            ("local_time", "9:30", {"local_time": "09:30"}),
            ("local_time", "24:00", {"local_date": "2026-05-19", "local_time": "00:00"}),
            ("window_open", "7:00", {"window_open": "07:00"}),
            ("window_close", "24:00", {"window_close": "00:00"}),
        ],
    )
    def test_a_near_miss_with_one_meaning_is_normalised(self, field, value, read_as):
        result = parse_response(
            json.dumps(
                {
                    "end_source": "scheduled_end_with_time",
                    "local_date": "2026-05-18",
                    "local_time": "17:00",
                    field: value,
                }
            )
        )
        assert {k: result[k] for k in read_as} == read_as

    @pytest.mark.parametrize(
        "field, value",
        [
            ("local_time", "5pm"),
            ("local_date", "28/04/2026"),
            ("local_date", "2026-02-30"),
            ("local_date", "20260428"),
            ("window_first_date", "9 July"),
        ],
    )
    def test_rejects_a_value_build_cannot_read(self, field, value):
        with pytest.raises(ValueError, match=field):
            parse_response(
                json.dumps(
                    {
                        "end_source": "scheduled_end_with_time",
                        "local_date": "2026-05-18",
                        "local_time": "17:00",
                        field: value,
                    }
                )
            )

    def test_a_midnight_with_a_non_string_date_is_rejected_not_crashed(self):
        with pytest.raises(ValueError, match="local_date"):
            parse_response(
                json.dumps(
                    {
                        "end_source": "scheduled_end_with_time",
                        "local_date": 20260518,
                        "local_time": "24:00",
                    }
                )
            )


def test_a_malformed_record_already_written_is_inferred_again(tmp_path):
    good = build_record(
        1,
        "desc",
        "2026-06-01T00:00:00+00:00",
        {"end_source": "not_found"},
        inferred_at="2026-06-01T00:00:00+00:00",
    )
    bad = build_record(
        1,
        "desc",
        "2026-06-01T00:00:00+00:00",
        {
            "end_source": "scheduled_end_with_time",
            "local_date": "2026-06-01",
            "local_time": "24:00",
        },
        inferred_at="2026-06-02T00:00:00+00:00",
    )
    path = tmp_path / "inferred.jsonl"
    write_jsonl(path, [bad])
    assert get_last_hash_by_case_id(path) == {}
    # an older readable record does not make the case current: its newest is unreadable
    write_jsonl(path, [good, bad])
    assert get_last_hash_by_case_id(path) == {}
    write_jsonl(path, [bad, good | {"inferred_at": "2026-06-03T00:00:00+00:00"}])
    assert get_last_hash_by_case_id(path)[1][0] == good["description_hash"]


class TestReadLog:
    def test_a_torn_line_is_skipped_wherever_it_falls(self, tmp_path, capsys):
        log = tmp_path / "inferred.jsonl"
        log.write_text('{"case_id": 1}\n{"case_id": 2, "no\n{"case_id": 3}\n{"case_id": 4, "n')
        assert [r["case_id"] for r in inference.read_log(log)] == [1, 3]
        assert "skipped 2 torn line(s), first at line 2" in capsys.readouterr().out

    def test_a_whole_log_reads_without_a_warning(self, tmp_path, capsys):
        log = tmp_path / "inferred.jsonl"
        log.write_text('{"case_id": 1}\n\n{"case_id": 2}\n')
        assert [r["case_id"] for r in inference.read_log(log)] == [1, 2]
        assert capsys.readouterr().out == ""

    def test_only_a_log_without_its_last_newline_ends_mid_line(self, tmp_path):
        log = tmp_path / "inferred.jsonl"
        assert not inference.ends_mid_line(log)
        log.write_text("")
        assert not inference.ends_mid_line(log)
        log.write_text('{"case_id": 1}\n')
        assert not inference.ends_mid_line(log)
        log.write_text('{"case_id": 1}\n{"case')
        assert inference.ends_mid_line(log)

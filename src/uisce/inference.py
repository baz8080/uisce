import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta

from uisce.config import DB_PATH, JSONL_PATH, LIFT_CATEGORIES, make_session
from uisce.rules import RULES_VERSION
from uisce.rules import extract as rules_extract

MODEL_URL = "http://localhost:1234/v1/chat/completions"
MODEL_NAME = "gemma-4-12b-qat"  # recorded identity; predates the publisher prefix below
MODEL_API_ID = "google/gemma-4-12b-qat"  # LM Studio now refuses the bare name
PROMPT_VERSION = 3
LLM_TIMEOUT = 600  # a CPU runner's first call reads the whole prompt cold, for minutes

PROMPT = """
You are a data extraction assistant. You read a single water outage / works notice and extract the raw end-time signal. You do NOT do any date maths or timezone conversion. Python does that afterwards. Your job is to read the text, decide which end-time signal is present, and report the date and a 24-hour local time.

You will be given two fields as comma separated values:
start_date: the start time of the event in UTC ISO 8601 format
description: free text describing the event. Update blocks are prepended to the original notice, newest first.

Rules for choosing the signal:
- A completion update reports that the works have finished. Look for phrases like "Works are now complete" or, in Irish, "Ta crioch leis an obair". This is the strongest signal.
- A scheduled end time is only an estimate of when works will finish.
- If both a completion update and a scheduled end time are present, always use the completion update.
- Descriptions may be in English, Irish, or both.

Step 1, do this before anything else: scan the WHOLE description for a completion phrase, top to bottom.
A completion phrase can appear anywhere, including inside an update block that sits above a longer
original notice that still talks about scheduled works. The original notice is stale text; it is not
a correction of the update. So:
- If a completion phrase appears ANYWHERE in the description, end_source is "completion_update", and
  the date and time you report are the ones attached to THAT phrase.
- Ignore every scheduled end time in the description once you have found a completion phrase. Do not
  report a scheduled date or time. Do not blend the two.
- Only if there is no completion phrase anywhere may you consider a scheduled end.

Recurring windows: works are often scheduled to repeat daily or nightly over a range of dates, for
example "works are scheduled to take place nightly from 10pm until 7am, from 08 July until 17 August"
or "daily from 9am until 6pm from 12 June until 15 June". These describe a repeating time window
across a date range. The end of the event is the LAST date in the range, at the window's closing time
(the time after "until" or "to" in the time-of-day part). In the first example that is 2026-08-17 at
07:00, so end_source is "scheduled_end_with_time", not "scheduled_end_date_only". Watch for typos
such as "unil" for "until", and for ranges written as "between 9 July and 27 July". Use only dates
that actually appear in the text.

When you find a recurring window, ALSO report the window itself: set recurrence to "daily", and
report window_open, window_close and window_first_date. Do not change how you report local_date and
local_time — they still mean the LAST date at the window's closing time, exactly as above. The window
fields are extra information, not a replacement.
- window_open: the time of day the window opens, "HH:MM" 24-hour. "10pm" is "22:00".
- window_close: the time of day it closes, "HH:MM". "7am" is "07:00".
- window_first_date: the FIRST date of the range, "YYYY-MM-DD".
Report recurrence as "daily" whenever the window repeats over a range of dates, whatever word the
notice uses for it — "daily", "nightly", "each night" are all "daily" here. A window that opens at
10pm and closes at 7am simply runs overnight; you do not need to say so, because window_close being
earlier than window_open already says it.
Set recurrence to "none" when the notice describes a single continuous period rather than a repeating
one, and leave the three window fields null. A notice that just says "works will take place from 9am
on 3 June until 5pm on 4 June" is one continuous period, not a recurrence: there is no repetition,
only a start and an end. If you are unsure, answer "none".

Read dates carefully. A day may be written with one digit or two ("3/05/2026" and "03/05/2026" are
the same date), and a time of day sits nearby in the same block. A single-digit day does not mean the
time is missing. If the block gives a time, report it.

Reading Irish time-of-day words:
- "rn" or "ar maidin" means AM.
- "in" or "iarnoin" means PM.

Reporting the time:
- Report the time as a 24-hour clock string "HH:MM" in Ireland local time. Do NOT convert the timezone. Just rewrite the local time in 24-hour form.
- 1pm is 13:00, 5:19pm is 17:19, 9am is 09:00.
- 12 noon (12:00pm) is 12:00. 12 midnight (12:00am) is 00:00.
- If the text already gives a 24-hour time such as 17:00, report it unchanged.

Report the date using the day/month/year in the text, rewritten as YYYY-MM-DD. Irish dates are day/month/year.

Set end_source to exactly one of:
- "completion_update": a completion update with a specific time was found
- "scheduled_end_with_time": a scheduled end with a specific time of day was found
- "scheduled_end_date_only": an end date was found but no time of day
- "not_found": no usable end-time signal
- "lifted_immediate": the notice says a previous order or restriction has been lifted with immediate effect, with no separate end time given. Report local_time as null unless the text itself states a time of day for the lift. Do not copy a time from start_date.

Output format:
Return exactly one JSON object and nothing else. No preamble, no explanation, no markdown fences. Write the notes field FIRST, as your reasoning, then fill the remaining fields to match that reasoning.

Fields:
- notes: string. Your reasoning: state whether a completion phrase appears anywhere in the description, then what phrase you used and why you chose that end_source.
- end_source: one of the five values above.
- local_date: "YYYY-MM-DD", or null only when end_source is "not_found".
- local_time: "HH:MM" in 24-hour Ireland local time, or null when only a date was found or nothing was found.
- recurrence: "daily" if the notice describes a time window repeating over a range of dates, otherwise "none".
- window_open: "HH:MM" the repeating window's opening time, or null when recurrence is "none".
- window_close: "HH:MM" the repeating window's closing time, or null when recurrence is "none".
- window_first_date: "YYYY-MM-DD" the first date of the range, or null when recurrence is "none".

Every one of these seven fields must be present in the object every time. Use null, not omission.

Do not include inferred_end or confidence. Those are computed later in Python.

Example (completion update, "Works are now complete at 4:13pm on 28/04/2026"):
{"notes":"Newest update block states works complete at 4:13pm on 28/04/2026. Completion update takes priority, so end_source is completion_update. No repeating window.","end_source":"completion_update","local_date":"2026-04-28","local_time":"16:13","recurrence":"none","window_open":null,"window_close":null,"window_first_date":null}

Example (completion update above a longer scheduled notice — the completion still wins):
Text: "Update 9:37am 13/07/2026: Works are now complete. ... Original notice: Works are scheduled to finish at 7:00am on 12/07/2026."
{"notes":"A completion phrase appears in the update block at the top: works complete at 9:37am on 13/07/2026. The scheduled 7:00am 12/07/2026 end below it is stale original text, so it is ignored. No repeating window.","end_source":"completion_update","local_date":"2026-07-13","local_time":"09:37","recurrence":"none","window_open":null,"window_close":null,"window_first_date":null}

Example (recurring nightly window):
Text: "Works are scheduled to take place nightly from 10pm until 8am from 08 July until 17 August."
{"notes":"No completion phrase. A repeating nightly window from 10pm to 8am runs until 17 August, so the event ends on the last date of the range at the window's closing time of 8am. The window repeats, so recurrence is daily, opening 22:00 and closing 08:00 from 08 July.","end_source":"scheduled_end_with_time","local_date":"2026-08-17","local_time":"08:00","recurrence":"daily","window_open":"22:00","window_close":"08:00","window_first_date":"2026-07-08"}

Example (recurring window the notice calls "daily" even though it runs overnight):
Text: "Works are now scheduled to take place daily from 10pm until 7am, from 9 July to 27 July."
{"notes":"No completion phrase. A window from 10pm to 7am repeats over 9 to 27 July. The notice says daily but the window closes earlier in the clock than it opens, so it runs overnight; recurrence is daily either way. The event ends on 27 July at the closing time of 7am.","end_source":"scheduled_end_with_time","local_date":"2026-07-27","local_time":"07:00","recurrence":"daily","window_open":"22:00","window_close":"07:00","window_first_date":"2026-07-09"}

Example (one continuous period, NOT a recurrence):
Text: "Works will take place from 9am on 3 June until 5pm on 4 June."
{"notes":"No completion phrase. This is a single continuous period with one start and one end, not a window repeating over a range, so recurrence is none. The end is 5pm on 4 June.","end_source":"scheduled_end_with_time","local_date":"2026-06-04","local_time":"17:00","recurrence":"none","window_open":null,"window_close":null,"window_first_date":null}

Example (single-digit day, time still present):
Text: "Update 9:17am 2/06/2026: Works are now complete."
{"notes":"Completion phrase with time 9:17am on 2/06/2026. The single-digit day is still a valid date and the time is present. No repeating window.","end_source":"completion_update","local_date":"2026-06-02","local_time":"09:17","recurrence":"none","window_open":null,"window_close":null,"window_first_date":null}

Example (nothing found):
{"notes":"No completion phrase and no scheduled end time or date in any block. No repeating window.","end_source":"not_found","local_date":null,"local_time":null,"recurrence":"none","window_open":null,"window_close":null,"window_first_date":null}
"""  # noqa: E501


def hash_description(description):
    return hashlib.sha256(description.encode("utf-8")).hexdigest()


_CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _is_iso_date(value):
    try:
        return bool(_ISO_DATE.fullmatch(value)) and bool(date.fromisoformat(value))
    except ValueError:
        return False


def unreadable_fields(result):
    """The fields build.py could not read, in a model reply or a JSONL record.

    The prompt asks for "HH:MM" and "YYYY-MM-DD", and nothing made the model
    comply: a "24:00", "5pm" or "28/04/2026" written to the JSONL raised in
    build.py and failed every CI build after it."""
    fields = [
        f
        for f in ("local_time", "window_open", "window_close")
        if result.get(f) is not None and not (isinstance(result[f], str) and _CLOCK.fullmatch(result[f]))
    ]
    fields += [
        f
        for f in ("local_date", "window_first_date")
        if result.get(f) is not None and not (isinstance(result[f], str) and _is_iso_date(result[f]))
    ]
    return fields


def record_state(record):
    return (record["description_hash"], record.get("prompt_version"), record.get("model"))


def parse_log(path):
    """(records, [(line number, text)] of the lines that do not parse). A line that
    does not parse was torn by a run that stopped part way."""
    records, torn = [], []
    with open(path) as log:
        for number, line in enumerate(log, 1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                torn.append((number, line.rstrip("\n")))
    return records, torn


def read_log(path):
    """Every whole record: a torn line is skipped rather than stop every reader after
    it, and uisce-check raises it as an issue."""
    records, _ = parse_log(path)
    return records


def ends_mid_line(path):
    if not path.exists() or path.stat().st_size == 0:
        return False
    with open(path, "rb") as log:
        log.seek(-1, 2)
        return log.read(1) != b"\n"


def readable_latest(records):
    """({case_id: its latest readable record}, [unreadable records newer than
    that]). The one reading of the JSONL that inference, build.py and the shadow
    eval share, so what is redone, what is published and what is compared agree."""
    latest, bad = {}, {}
    for record in records:
        pick = bad if unreadable_fields(record) else latest
        current = pick.get(record["case_id"])
        if current is None or record["inferred_at"] > current["inferred_at"]:
            pick[record["case_id"]] = record
    newer = [
        r for case_id, r in bad.items() if case_id not in latest or r["inferred_at"] > latest[case_id]["inferred_at"]
    ]
    return latest, newer


def current_states(latest, newer_unreadable):
    """The state each case is judged current by: its latest readable record's,
    unless a newer unreadable record means it must be redone."""
    redo = {r["case_id"] for r in newer_unreadable}
    return {case_id: record_state(r) for case_id, r in latest.items() if case_id not in redo}


def get_last_hash_by_case_id(jsonl_path):
    """Latest (description_hash, prompt_version, model) per case. A case is up
    to date only when the hash and version still match AND its record came from
    a current extractor, so bumping PROMPT_VERSION re-infers the whole corpus
    while bumping RULES_VERSION re-runs only the rules-produced cases. A case
    whose newest record build.py cannot read is left out, so it is redone."""
    if not jsonl_path.exists():
        return {}
    return current_states(*readable_latest(read_log(jsonl_path)))


def is_current(state, description):
    if state is None:
        return False
    digest, version, model = state
    return (
        digest == hash_description(description) and version == PROMPT_VERSION and model in (MODEL_NAME, RULES_VERSION)
    )


def cases_needing_inference(conn, last_state_by_case_id, force=False):
    cur = conn.execute("SELECT id, start_date, description, work_category FROM cases WHERE description IS NOT NULL")
    return [
        {"id": case_id, "start_date": start_date, "description": description}
        for case_id, start_date, description, category in cur
        if category not in LIFT_CATEGORIES
        and (force or not is_current(last_state_by_case_id.get(case_id), description))
    ]


def get_cases_needing_inference(db_path, last_state_by_case_id, force=False):
    with closing(sqlite3.connect(db_path)) as conn:
        return cases_needing_inference(conn, last_state_by_case_id, force)


def build_payload(start_date, description):
    return {
        "model": MODEL_API_ID,
        "messages": [
            {
                "role": "user",
                "content": f"{PROMPT}\n\nstart_date: {start_date}\ndescription: {description}",
            }
        ],
        "temperature": 0,
        # gemma-4 defaults to thinking mode in LM Studio; per-call override is the
        # only thing that works, same as qwen (see model-and-runtime-benchmarks.md).
        "reasoning_effort": "none",
    }


def call_llm(session, start_date, description):
    payload = build_payload(start_date, description)
    resp = session.post(MODEL_URL, json=payload, timeout=LLM_TIMEOUT)
    resp.raise_for_status()
    body = resp.json()
    choice = body["choices"][0]

    # A context too short for prompt + notice leaves the model a handful of
    # tokens and it stops mid-string. Left to reach json.loads that surfaces as
    # "Unterminated string", which reads like a bad answer rather than a
    # truncated one, so name it here instead.
    if choice.get("finish_reason") == "length":
        usage = body.get("usage") or {}
        raise ValueError(
            f"response truncated: the model stopped after "
            f"{usage.get('completion_tokens', '?')} tokens with "
            f"{usage.get('prompt_tokens', '?')} of prompt. Raise the context "
            f"length {MODEL_NAME} is loaded with in LM Studio."
        )
    return choice["message"]["content"]


def _normalise(result):
    """Rewrite the model's near-misses that have one meaning: "9:00" is
    "09:00", and "24:00" is 00:00 at the end of the day it names."""
    for field in ("local_time", "window_open", "window_close"):
        value = result.get(field)
        if isinstance(value, str) and re.fullmatch(r"\d:\d\d", value):
            result[field] = "0" + value
    if result.get("window_close") == "24:00":
        result["window_close"] = "00:00"
    local_date = result.get("local_date")
    if result.get("local_time") == "24:00" and isinstance(local_date, str) and _is_iso_date(local_date):
        result["local_date"] = (date.fromisoformat(result["local_date"]) + timedelta(days=1)).isoformat()
        result["local_time"] = "00:00"
    return result


def parse_response(response_text):
    """The model's answer, near-misses normalised. Anything still unreadable fails
    the case loudly, so it keeps its previous record; storing it as not_found
    would silently replace a good published answer with none."""
    result = json.loads(response_text)
    if not isinstance(result, dict):
        raise ValueError(f"Expected a JSON object, got: {response_text[:80]!r}")
    result = _normalise(result)
    if unreadable := unreadable_fields(result):
        raise ValueError("unreadable " + ", ".join(f"{f} {result[f]!r}" for f in unreadable))
    return result


def build_record(case_id, description, start_date, result, model=MODEL_NAME, inferred_at=None):
    return {
        "case_id": case_id,
        "description_hash": hash_description(description),
        "start_date": start_date,
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "notes": result.get("notes"),
        "end_source": result.get("end_source"),
        "local_date": result.get("local_date"),
        "local_time": result.get("local_time"),
        # v3: the repeating window, when the notice describes one. build.py reads
        # these with .get() so a v2 record still projects cleanly.
        "recurrence": result.get("recurrence"),
        "window_open": result.get("window_open"),
        "window_close": result.get("window_close"),
        "window_first_date": result.get("window_first_date"),
        "inferred_at": inferred_at or datetime.now(UTC).isoformat(),
    }


def run(argv=None):
    parser = argparse.ArgumentParser(description="Infer end-time signals for cases")
    parser.add_argument(
        "--force",
        action="store_true",
        help="re-infer every case, even if description and prompt version match",
    )
    parser.add_argument("--limit", type=int, default=None, help="stop after N cases (useful on slow local hardware)")
    parser.add_argument(
        "--rules-only",
        action="store_true",
        help="answer what the rules cover and leave the rest for a run with the model",
    )
    parser.add_argument("--count", action="store_true", help="print how many cases wait, and stop")
    args = parser.parse_args(argv)

    last_state_by_case_id = get_last_hash_by_case_id(JSONL_PATH)
    cases = get_cases_needing_inference(DB_PATH, last_state_by_case_id, force=args.force)
    if args.count:
        print(len(cases))
        return 0
    if args.limit is not None:
        cases = cases[: args.limit]
    print(
        f"{len(cases)} cases to process ({RULES_VERSION} first, falling back to {MODEL_NAME} prompt v{PROMPT_VERSION})"
    )

    # Rules first, LLM fallback (notes/rules-vs-llm-end-times.md). The session
    # is only opened on the first abstention, so a run the rules fully cover
    # never needs LM Studio at all.
    session = None
    results_by_hash = {}
    counts = {RULES_VERSION: 0, MODEL_NAME: 0}
    left_for_llm = 0
    failed = 0

    with open(JSONL_PATH, "a") as out:
        if ends_mid_line(JSONL_PATH):
            # end the torn record so the first new one is not glued onto it
            out.write("\n")
        for i, case in enumerate(cases):
            try:
                description_hash = hash_description(case["description"])

                # Multi-pin events share one description; extract it once.
                cached = results_by_hash.get(description_hash)
                if cached is None:
                    result = rules_extract(case["start_date"], case["description"])
                    if result is not None:
                        model = RULES_VERSION
                    elif args.rules_only:
                        left_for_llm += 1
                        continue
                    else:
                        if session is None:
                            session = make_session()
                        raw = call_llm(session, case["start_date"], case["description"])
                        result = parse_response(raw)
                        model = MODEL_NAME
                    results_by_hash[description_hash] = (result, model)
                else:
                    result, model = cached
                counts[model] += 1

                record = build_record(
                    case["id"],
                    case["description"],
                    case["start_date"],
                    result,
                    model=model,
                )

                out.write(json.dumps(record, sort_keys=True) + "\n")
                out.flush()
                if i % 5 == 0:
                    print(f"{i}/{len(cases)} done")
            except Exception as error:
                failed += 1
                print(f"Failed case {case['id']}: {error}")
                out.flush()
    print(
        f"{counts[RULES_VERSION]} cases answered by {RULES_VERSION}, "
        f"{counts[MODEL_NAME]} by {MODEL_NAME}"
        + (f", {left_for_llm} left for the LLM" if args.rules_only else "")
        + (f", {failed} failed" if failed else "")
    )

    # A failed case writes no record, so the next run picks it up again and the
    # corpus is short one answer until it does. Exiting 0 on that made a run
    # that extracted nothing look like a run with nothing to do.
    return 1 if failed else 0

# Rules vs LLM for end-time extraction

Most notices follow a template, so a set of text rules reads the end time for about 93% of them in under a second; the language model handles the rest.

**2026-08-21.** Question: how much of `uisce-infer`'s LLM work is actually language
understanding, and how much is template filling a regex could do on a CPU? Answer:
**~93% is template filling.** A rules extractor (`src/uisce/rules.py`, `rules-v1`)
covers 92.7% of the corpus with 99.99% agreement against the LLM on the cases it
answers, in 0.6 seconds where a corpus inference run takes ~11 GPU-hours. The
hypothesis is accepted; the architecture is **rules first, LLM fallback for
abstentions** — the same shape data-quality.md already recommended for the overrun
metric ("regex first with an LLM fallback"), now measured for the end-time signal
itself.

This closes the gap model-and-runtime-benchmarks.md left open: that note tested
every way to make the *LLM* faster (concurrency, qwen3.5-9b, speculative decoding,
MoE-on-MLX) and closed them all, but never asked whether most calls needed a model
at all.

## Acceptance criteria, fixed before any measurement

The LLM's demonstrated floor is 219/219 on site-relevant labelled rows (rounds 1+2,
see end-time-eval.md), a 95% lower bound of ~98.3%, so rules must not become the
accuracy bottleneck. Accept iff:

| # | Criterion | Threshold | Measured | |
|---|---|---|---|---|
| 1 | Corpus coverage | ≥ 60% | **92.7%** (10,068/10,860) | pass |
| 2 | Agreement with LLM on answered | ≥ 98%, overall and per emitted class | **99.99%** (10,067/10,068); completion 6,670/6,671, scheduled 3,397/3,397 | pass |
| 3 | After adjudicating every disagreement | rules-wrong ≤ 0.3% of answered AND ≤ LLM-wrong | rules-wrong **0**, LLM-wrong **1** | pass |
| 4 | Labelled rounds | 0 wrong emissions | **0** (round 2: 110/110 answered, 91.7% coverage; round 1: 73/73, 64.0% on the stratified draw) | pass |

Comparison everywhere is `(end_source, local_date, local_time)` at minute
precision. A rules answer on a case the LLM read as `recurrence: daily` counts as
a disagreement even when those three fields match, because the rules record would
drop the window the site expands.

## What rules-v1 is

`extract(start_date, description)` returns the same seven-field dict as prompt v3,
or `None` to abstain. It emits **only** `completion_update` (the
`**Update H:MMam D/M/Y**` header of the block containing an English completion
phrase) and `scheduled_end_with_time` (`until <time> on <date>` and
`estimated completion/restoration time of <time> on <date>` in the newest block).
Everything else abstains by construction:

- `not_found` is never emitted — a template not matching is evidence about the
  rules, not the notice.
- `scheduled_end_date_only` is never emitted — a date without its time becomes
  23:59:59 in `build.py:reported_end_utc`, an up-to-24h silent shift.
- Recurring windows abstain (RECURRENCE_TEXT — now in config.py — plus an
  enumerated-day-list pattern): the window *values* are what needed a language
  model (site.py:recurring_events).
- Lift wording, Irish-only completions, unparseable headers, invalid dates, two
  distinct ends in one block, and any `until` the pattern couldn't read in full
  all abstain.

Measured with `uv run uisce-eval-rules-shadow` (compares rules to the LLM's
latest-per-case JSONL answer for every hash-stable case; disagreements go to
`data/eval/rules_shadow_<date>.csv`) and
`uv run uisce-eval-replay --extractor rules` (scores against the human labels).

## The four corpus disagreements, adjudicated

The first shadow run (pre-freeze) disagreed on 4 of 10,075 answered cases. All
four were read in full:

- **237463 — the LLM is wrong, rules right.** Header `**Update 2:42pm
  02/07/2026**`; the LLM answered 14:22 — a digit transposition of exactly the
  kind it was benchmarked as never making. It stands as the one residual
  disagreement, left in place per the no-backfill rule below.
- **232976 — garbled at source** (`until 6pm on 9 May until 9pm 13 May`), already
  recorded in recurrence_review_2026-08-02.csv; the model reads it as a repeating
  window. Rules took the first `until`. Now abstains.
- **236066 — `17 June, 18 June and19 June`**: the missing space after "and"
  defeated the day-list guard, so rules read a single day where the model
  correctly saw three. Now abstains.
- **240600 — `until 5pm on 05 August until 07 August`**: a date range the model
  reads as recurring; rules took the first end. Now abstains.

Both fixes are strictly narrowing (more abstention, no new emissions), the only
kind of tuning allowed against observed disagreements without a fresh labelled
round. One iteration total; frozen as rules-v1. After the freeze the shadow eval
reads 10,068 answered / 1 disagreement (the LLM's transposition) / 0 on
LLM-recurring cases, and both labelled rounds still show 0 wrong emissions.

## What the LLM keeps (the abstention taxonomy, 792 cases)

| n | LLM class | why rules abstain |
|---|---|---|
| 381 | not_found | no template at all ("we are investigating", boil notices) |
| 117 | completion_update | completion phrase with an unparseable or absent header |
| 108 | scheduled_end_with_time | recurrence wording — model territory |
| 91 | lifted_immediate + not_found | lift wording |
| 27 | scheduled_end_with_time | enumerated day lists |
| 15 | mixed | Irish-only completion (`críoch leis an obair`) |
| 12 | scheduled_end_with_time | an `until` the pattern couldn't read (garbled/range/"further notice") |
| 41 | scheduled_end_with_time | two candidate ends, unusual time forms, other |

Nothing in the residue is a class the rules should have answered: it is exactly
the language-understanding tail the model earns its keep on.

## Rejected alternatives

- **Rules handle recurring windows too.** Rejected without measurement:
  site.py:recurring_events already settled that detection is the easy half and
  the window values needed a model, and 2 of the 4 corpus disagreements were
  range forms the rules mis-read as single ends. Detection patterns here exist
  only to abstain.
- **Rules emit `not_found` for the "we are investigating" template.** Rejected:
  turns absence of a match into a claim, and buys nothing — those cases are
  cheap for the LLM and mostly boil notices that are structurally `not_found`
  anyway.
- **Full replacement, no LLM fallback.** Rejected: 7.3% of the corpus (792
  cases) is real language work — recurring windows, lifts, Irish, garbled text —
  and it is precisely the part with the site's hardest failure modes.
- **Widening the prompt instead of adding rules.** Already rejected for the
  sibling overrun problem (data-quality.md, "regex first with an LLM fallback,
  *not* a widened pv2 prompt"); pv2→pv3 also showed prompt widening costs ~2x
  runtime (end-time-eval.md).
- **Tuning rules against the labelled rounds.** Not done, deliberately: the 234
  labelled rows are the *judge*, so patterns were derived from corpus frequency
  surveys and the shadow eval, and round replays only gated (0 wrong emissions
  before and after the one tuning pass). Residual overfitting risk is real but
  bounded; the clean out-of-sample check is below.

## Consequences for `uisce-infer` (the hybrid)

- Rules records stamp `model: "rules-v1"` and the `prompt_version` whose
  semantics they mirror — the JSONL schema already carries both fields, so no
  migration. Any pattern or precedence change bumps `RULES_VERSION`, the same
  discipline PROMPT_VERSION carries.
- Staleness keys on the model too: bumping RULES_VERSION re-runs only
  rules-produced cases; bumping PROMPT_VERSION re-runs everything, as before.
- **No backfill.** Historical LLM records stand even where the shadow eval shows
  rules would disagree (that is 1 case, and it is the LLM's error): unchanged
  descriptions are never re-extracted, by the same hash-skip rule as always.
  Rules answer new and changed cases only.
- A corpus re-run after a future RULES_VERSION bump costs seconds, not 11 hours,
  which removes the main cost end-time-eval.md attributes to prompt bumps — for
  the 93%, at least.

## Out-of-sample validation (done 2026-08-21)

The shadow eval measures agreement on cases the LLM has already seen and the
labelled rounds predate rules-v1, so the clean check was one fresh round:
`uv run uisce-eval-sample-fresh` (~5 min of GPU for 120 unseen cases), label it,
then `uv run uisce-eval-replay --extractor rules --csv <new round>`. Expected:
0 wrong emissions at ~90% coverage.

**Drawn and inferred the same day (local, GPU):**
`data/eval/end_time_sample_2026-08-21_gemma-4-12b-qat_pv3.csv`, 120 unseen
cases, seed 42. Before any labelling, rules-v1 vs the LLM on those fresh
cases: **coverage 110/120 (91.7%), agreement 110/110, zero disagreements**
(completion 71 agree / 3 abstain, scheduled 39/39 answered, all 7 not_found
abstained). The first hybrid production run the same morning answered 1 of 4
backlog cases with rules and fell back to the LLM for the rest, as designed.

**Human-labelled the same day, and the truth gate passed:** all 120 rows
`correct` for the LLM (pv3's second perfect uniform round), and rules-v1
scored **110/110 on every row it answered — 0 wrong emissions at 91.7%
coverage**, exactly the expectation above. These 120 cases were never used to
derive or tune any pattern, which is what retires the overfitting caveat in
"Rejected alternatives": the evidence now stands on three legs — 354
human-labelled rows across three rounds (0 wrong emissions on all of them),
the 10,860-case corpus shadow, and this unseen draw.

## CI runs the rules half (2026-08-21)

`uisce-infer` grew a `--rules-only` flag and `Build DB` runs it every build: the rules answer what they cover, abstentions are counted and left for a local LLM run, and the JSONL is committed back to `main` after the release is published (so it never references a case the latest release lacks). `data/inferred_end_times.jsonl merge=union` in `.gitattributes` lets CI's appends and a local run's appends merge instead of conflicting; `build.py:latest_per_case` keys on `inferred_at`, so the order the union leaves them in does not matter.

Where the JSONL lives was the real question — esb and lifts keep collected data in `*-data` repos. Two alternatives were rejected:

- **A `uisce-data` repo.** The esb/lifts split exists because the Pi is the writer and the raw logs are the source of truth. Here the source of truth (the DB) is already off-repo as a release, and the JSONL is a derived cache of it. A data repo would add a checkout to every workflow and put the JSONL↔DB freshness guard (above) across two repos, for no gain in history or size — the JSONL costs ~4 MB of packed repo after 39 commits.
- **The JSONL as a release asset beside `uisce.db`.** Two writers on one blob means last upload wins and the other's records are silently lost; git at least conflicts loudly, and `merge=union` resolves it.

## rules-v2: midnight, tanker hours, bilingual completions (2026-09-24)

"until midnight on the 11th" can mean the start or the end of that day. The rules now read it as the end of the day when the works started that day, as the start when the notice says "12am on the 22nd" after a start the day before, and give up otherwise. An "until" about a water tanker is not the works' end, and an English completion under an Irish one is read.

A review of the 2026-09-23 release found three wrong readings in rules-v1, each emitting or
withholding an answer the site then published. All three are fixed in `rules-v2`, with a
fourth, smaller widening that fell out of checking the cases the review named.

**1. "until midnight on D" after a start on D.** "from 2pm until midnight on 11 September"
(244089) was read as 11 September 00:00, fourteen hours before the works began and before
the notice was published, so build.py nulled the span.
245031 ("from 8pm until midnight on 29 September") ended twenty hours before its own start.
Now a 00:00 end (midnight, 12am) is read against the `from` directly before its `until`:

- a start earlier the same day (no date of its own, or D): D+1 00:00;
- a start the day before ("from 9pm on 21 May until 12am on 22 May", 233690): D 00:00, as
  before;
- no start, a start two or more days earlier, or `estimated completion time of midnight`:
  abstain. "until midnight on 9 May" alone is either end of the day.

Rejected: always D+1 (turns the 21-to-22 May shape into a 27-hour outage); always the date
as written (the bug); reading the no-start form as the end of D. The last is probably right
(232957 and 234332 were published the afternoon of the D they name, so D 00:00 is already in
their past) but it is a reading, and reading is the model's job.

**2. Tanker hours are not the works' end.** "An alternative water supply will be available
at ... from 4:30pm until 11:59pm on 22 July" was emitted as the end of a pump failure with no
stated end (239696, and pins 239697/239698); the case closed on 25 July. An `until` in
a sentence about an alternative supply (alternative water, tanker, bowser, water station,
bottled water, standpipe) is no longer a candidate end. Where it was the only one the rules
abstain; where it had been competing with the works' own end, which made v1 abstain on two
candidates, the works' end is now read. Rejected: abstaining on any notice that mentions an
alternative supply, which would drop 62 scheduled answers that are right today.

**3. An English completion below an Irish one.** The Irish-completion check ran per block, so
a bilingual update, Irish block first ("11:31rn 23/09/2026 - Tá críoch leis an obair...") and
the English "Update 11:31am 23/09/2026 Works are now complete" below it, abstained on the
Irish block before reaching the English one (244925). The corpus has 129 of these. Now an
Irish completion abstains only when the next block with any text in it carries no English
completion; otherwise the English block's header is read. Rejected: requiring the two
headers to agree. 121 of the 129 do, but the Irish header is the unreliable one (232673 says
`8:17rn` against `8:17pm`, 236544 names March for a June notice, 244926 `4:24rn` against
`4:24pm`) and 3 more do not parse at all (`9:38 rn` with a space), so agreement would throw
away the good header to protect the bad one. 15 Irish-only completions still abstain.

**4. A 24-hour time with a stray `pm`.** `**Update 16:59pm 23/09/2026**` (245025) was
unparseable, so its completion abstained and the stale schedule stood. An hour 13-23
followed by `pm` now reads as the 24-hour time; `14:13am` still abstains. 33 such tokens in
the corpus, 31 with `pm`; the LLM read every one of those it answered as the 24-hour time.

### Measured on the 2026-09-23 release

`uv run uisce-eval-rules-shadow` against the release DB and the committed JSONL: rules-v2
answers 12,822 of 13,556 compared cases (94.6%), agreeing on 12,803 (99.85%), 0 on
LLM-recurring cases. That comparison now includes 2,686 rules-v1 records; against the LLM's
own records alone (10,870 hash-stable gemma cases):

| | rules-v1 | rules-v2 |
|---|---|---|
| answered | 9,970 (91.7%) | 10,137 (93.3%) |
| agree | 9,969 | 10,120 |
| disagree | 1 | 17 |

What moved on those 10,870, by change:

| change | effect | vs the LLM |
|---|---|---|
| midnight, same-day start | 15 ends move to D+1 00:00 | 15 disagree: the LLM is wrong (8 are the pins of one event, 231693-231700) |
| midnight, no usable start | 5 abstain (232219, 232957, 233026, 234332, 239927) | were agreeing on D 00:00 |
| tanker hours | 3 abstain (239696-239698); 29 newly answered | the 3 were agreeing on the tanker's 23:59; the 29 all agree |
| bilingual | 125 newly answered completions | 124 agree; 244190 disagrees |
| 24-hour `pm` | 18 completions, 3 schedules newly answered | all agree |

The 17 disagreements, read in full: the 15 midnight rows; 237463, the LLM's digit
transposition from the rules-v1 section above; and 244190, where the Irish header says
`3:39 in` and the English one `3:49pm`. The rules read the English header, as they do
everywhere; the text cannot say which is true.

Labelled rounds (`uisce-eval-replay --extractor rules`): round 1 73/73 (64.0% coverage,
unchanged); the 2026-08-21 round 113/113 (94.2%, was 110/110); round 2 111/112 (93.3%, was
110/110). The one miss is 231853, "from 4pm until midnight on 30 April", labelled correct at
30 April 00:00. That instant is 15h49m before the notice was published at 15:49 on 30 April;
the label accepted the model's reading and is exactly what fix 1 corrects. The CSV is
recorded data and stays as it is.

`uisce-infer --rules-only` against a copy of the release DB and a copy of the JSONL: 2,716
cases selected (the RULES_VERSION bump makes every rules-v1 record stale), 2,695 answered,
21 left for the LLM. Latest record per case against the committed JSONL:

- 2,683 rules-v1 records restamped `rules-v2` with the identical answer;
- 2 changed: 244089 and 245031, a day later at 00:00;
- 4 stale records replaced: 244845, 244925 and 245025 go from their original schedule to a
  completion (22/09 09:38, 23/09 11:31, 23/09 16:59), 244538 from a superseded schedule to
  the current one;
- 6 never-inferred cases answered (4 scheduled, 2 completion);
- rules-v2 emitted 1,773 `completion_update` and 922 `scheduled_end_with_time`, nothing else.

The first CI build after this merges appends those 2,695 lines (the JSONL goes from 19.8 MB
to 21.1 MB). No historical gemma record changes: the no-backfill rule stands, so the 15 LLM
midnight rows and the 3 tanker rows are still published until the prompt is fixed
([#102](https://github.com/baz8080/uisce/issues/102)).

### Build no longer hides a stale record or crashes on a bad one (same day)

Two build.py changes shipped with rules-v2, because the review found both by following the
cases above:

- A case whose newest record `uisce-infer` would redo (description changed, or extractor or
  prompt retired, decided by the same `is_current` the inference run uses) still publishes
  that record, the best there is, but build now prints a `::warning::` listing them. Before
  rules-v2, 244925's completion sat behind a record for its pre-completion text with nothing
  said. On the rules-only run above, 6 remain (5 open): 243084 (its `start_date` is now NULL
  in the DB, so no year resolves), 244237/244239/244243 (recurring), 244597 ("until midnight
  23 September" with no "on") and 244720 (two notices concatenated).
- A model value build cannot read ("24:00", "5pm", "28/04/2026", a window "7:00") is refused
  by `parse_response`, so the case counts as failed and is retried; one already in the JSONL
  is left out with a `::warning::` and its case inferred again. Before, any of them raised in
  build and failed every CI build after it, and a raise after `DROP TABLE` left
  `inferred_cases` empty because the DROP had autocommitted. The rebuild is now one
  transaction. The committed JSONL has 0 such records in 33,974.

### Amended after code review, same day

A code review of the PR found three places where rules-v2 answered what rules-v1 left to the
model, against the abstain-on-ambiguity rule, and changed them before merge:

- **Tanker hours abstain; they are never dropped.** Skipping an alternative-supply `until`
  could leave one candidate where the skipped one had made two: a revising update ("an
  alternative supply is available until 9pm") over the stale original ("from 9am until 5pm")
  emitted the stale 17:00. An `until` in an alternative-supply sentence now makes the rules
  abstain, as v1 effectively did, so the 29 newly answered above go back to the model; the
  3 tanker emissions (239696-239698) still abstain. `ALTERNATIVE_SUPPLY` also gained word
  boundaries, so "wastewater station" is not a water station.
- **Midnight after a start the day before abstains unless it says "12am".** "from 9am on 21
  July until midnight on 22 July" is 15h or 39h, and a second pass found a 6pm start no
  better (6h or 30h), so no start-time cutoff: after a start the day before, only the
  literal "12am on D" (233690, "from 9pm on 21 May until 12am on 22 May") reads D 00:00, and
  the word "midnight" abstains.
- **The Irish completion's English twin must be the same day's update.** The next block with
  text could be an older update, whose header was then read. The two blocks' dates must now
  match; the Irish date is its parsed header's (so "10.15rn" works), else the date the block
  opens with, so a time too garbled for the header pattern (244845, "9:38 rn") still passes. The rejected "headers must agree" above
  compared times as well; this compares dates only.

Re-measured against the same 10,870 hash-stable gemma records: rules-v2 answers 10,082
(92.8%, was 10,137), agrees on 10,065, and the 17 disagreements are the same 17. Against the
rules-v1 records it disagrees on 2 (244089 and 245031, the midnight fix) and abstains on 2.
The labelled rounds replay unchanged: 73/73, 110/111 (231853 as above) and 113/113. Of the
2,691 cases whose latest record is rules-v1, rules-v2 abstains on 4 (243084, whose
`start_date` is NULL; 244538, 244584, 244720): CI's `--rules-only` run cannot replace those,
so their v1 answer stands, in the stale warning, until the LLM residue is run by hand.
`uisce-eval-rules-shadow` now compares against the model's own records only; before, the
rules-v1 records on the other side compared the rules with themselves.

On the build side: the safe near-misses in a model reply are normalised ("9:30" is "09:30",
"24:00" is 00:00 of the next day, a window closing "24:00" closes "00:00") and anything else
still fails the case, loudly. Storing it as `not_found` was tried and withdrawn on a second
pass: it would silently replace a good published record with none, where a failure keeps
that record and shows in the run's count. The newest-record reading is one function, `readable_latest`, shared by
`uisce-infer`, `uisce-build-inferred` and the shadow eval; a case whose newest record is
unreadable is redone and warned about until it is, and the stale warning asks inference's
own selection instead of re-implementing it. It no longer counts "open" by the feed's status.

## rules-v3: headers without asterisks, a stray "am", tanker hours, the standard window (2026-12-15)

In late September the feed began writing its update header without the
asterisks around it, and the rules, which looked for the asterisks, stopped reading a tenth of
October's completions. rules-v3 reads the bare header, and three more shapes that had been
waiting on the model: a 24-hour time with "am" after it, a works end beside a tanker's hours,
and the one standard sentence for a nightly window. It answers 465 more notices and changes
no answer rules-v2 gave.

Measured on the 2026-12-15-0344 release (20,410 cases with a description) and the JSONL on
`main`. The last run of the model was 23 November: 155 cases were waiting on it, 26 of them
open, and 42 published a superseded schedule under a text that said the works were complete.

**What drifted.** Share of completion notices the rules could not read, by month of start:
0.4% or less from April to August, 2.4% in September, 10.8% in October, 6.9% in November,
4.3% in December. All abstentions: 13.5% of October's notices and 10.0% of November's,
against 4% to 7% before. The header now arrives three ways: `**Update 4:17pm 25/11/2026**`,
`Update 4:17pm 25/11/2026` and `9:39am 5/11/2026`.

### The four changes

1. **A header without asterisks.** Read where it opens the text, and after a sentence end
   or the `LA01` that closes the Irish block only in a text that itself opens with a header:
   all 320 bare headers in the corpus are one or the other (304 open the text, 16 follow an
   Irish block that does). It must carry a numeric date, which the notice's own prose never
   does. A time and date inside a sentence, a sentence opening on one in a notice with no
   header, and a header behind a single asterisk (246307, `*Update 3:24 8/10/2026*`, one of
   two), still abstain.
2. **An hour from 13 to 23 with minutes and "am" is the 24-hour time.** `15:38am` is 15:38.
   53 headers; rules-v2 abstained on all of them ("`14:13am` still abstains", above). The
   model read 28 as the 24-hour time and 25 as 01:38: see below. `14am` with no minutes
   still abstains, there being none in the corpus to measure.
3. **A works end beside tanker hours, where the notice has no update block.** The tanker's
   `until` is set aside and the works' own end read, only when exactly one other end is left
   and its sentence is the works' ("Works are scheduled to take place", "Works now have an
   estimated completion time"). Any update block, starred or bare, abstains as before: that
   is the revising-update trap rules-v2's review closed.
4. **The standard repeating sentence.** "Works are scheduled to take place nightly from 10pm
   until 8am from 10 July until 17 August" is read with its window: the end is the last date
   at the closing time, as the prompt defines it, and the window fields are the four values
   as written. One such sentence in the newest block, no other `until`, no lift wording or
   day list, no update block over it (none of the 35 has one), a range that runs forward, a
   window that does not cover the whole day or close at midnight (none of the 35 does). This
   reverses "Rules handle recurring windows too. Rejected without measurement" above, for
   this one sentence, on measurement.

### Against the model's own records

| change | newly answered | hash-current gemma record | agree |
|---|---|---|---|
| bare header, stray "am" | 352 completions | 295 | 269 |
| tanker hours | 78 schedules | 78 | 78 |
| standard window | 35 windows | 35 | 35, on all seven fields |

57 of the 352 completions had no current record at all. No rules-v2 answer changes, of
18,868; coverage goes from 92.4% to 94.7% (19,333).

**The 26 disagreements are the model's errors.** 25 are the stray "am": it read `15:38am` as
01:38 and `13:25am` as 01:25. Under its reading 13 of the 25 end before the notice was
published; under the 24-hour reading every one falls between publication and `closed_at`.
They are 244644, 244882, 245286, 245387, 245408, 245422, 245460, 245471, 245559, 245611,
245667, 245678, 245768, 245826, 246077, 246165, 246363, 246409, 246561 and 249893 to 249898
(six pins of one event). The 26th is 248777, a bilingual notice whose Irish header says `3in`
and whose English one says `3pm`: the model answered 03:00, against its own prompt.

`uv run uisce-eval-rules-shadow`: rules-v3 answers 10,490 of 11,468 compared gemma records
(91.5%) and agrees on 10,447 (99.59%). The 43 disagreements are the 17 of rules-v2 and
these 26; none differs on a window (`data/eval/rules_shadow_2026-12-15.csv`). The eval's
`compare` now counts a window only one side reports, or reports differently, as its own
bucket, where before any rules answer on a model-recurring case was, and the CSV carries
both sides' windows.

Labelled rounds (`uisce-eval-replay --extractor rules`): round 1 77/77 at 67.5% coverage
(was 73/73); the four new rows are standard windows (232613, 235461, 236700, 238001) and
their end is labelled correct, the window values not being part of that round's labels.
Round 2 111/112 at 93.3%: one new row, 239198, a tanker notice, correct; the miss is 231853
as before. The 2026-08-21 round 113/113, unchanged. No labelled round holds a bare header,
all three having been drawn before September: for that change the evidence is the shadow
agreement, the 26 adjudicated above, and 31 newly answered notices read by hand (14
completions, 12 tanker notices, 5 windows, all right). And one check out of sample: the
model, run fresh over the 155 notices waiting on it, gave the answer rules-v3 gives on 57 of
the 57 it now reads, all completions.

`uisce-infer --rules-only` against copies of the release DB and the JSONL: 8,942 cases
selected, 8,843 answered, 99 left for the model (155 before).

- 8,786 rules-v2 records restamped `rules-v3` with the identical answer;
- 34 stale schedules replaced by the completion their text now states;
- 23 never-inferred cases answered, all completions;
- build's stale warning goes from 53 cases to 20, never-inferred from 102 to 79;
- the JSONL goes from 47,193 lines to 56,036 (26.5 MB to 31.0 MB).

No historical gemma record changes: the no-backfill rule stands. The 113 tanker and window
cases keep a gemma record that says the same thing; the 26 misreads above stayed published
until 2026-12-24 ("41 misread records corrected", below).

### 41 misread records corrected (2026-12-24)

The 26 misreads above, and 15 of the 21 that read "until midnight on D" as the start of D
(231693 to 231700, 231812, 231853, 232292, 232318, 238423, 240587, 240993), had a record each
appended to the log with the answer rules-v3 gives today. No model ran, and the old records stay
in the log. It is a one-off for these named cases: the no-backfill rule stands.

Measured on the 2026-12-24 release: the national outage median goes from 12.4h to 12.2h in
September and from 17.1h to 17.0h in October, and Mayo's in September from 11.5h to 7.8h. No
letter moves and none of the ten longest does.

Bumping the prompt was rejected: it makes all 20,500 or so records stale and needs a hand-run
model pass and a fresh eval. Letting a rules answer replace any model record it disagrees with was
not needed: beyond these 41 only two records differ (237463, 244190), by 20 and 10 minutes. Eight
midnight records the rules abstain on stay as they are (232219, 232957, 233026, 234332, 239927,
244597, 245533, 245534). All are scheduled ends.

### Measured and left out

- **A rule for lift wording.** 135 of 138 agree, and it would move nothing: 137 of the
  model's 138 `lifted_immediate` records are in the lift categories the site ignores.
- **Reading an Irish-only header.** 29 of 35 agree with the model. The misses are mistyped
  headers (236544 dates a June notice in March, 246378 says `11:11in` for the morning), the
  finding of the rules-v2 section again. 67 Irish-only completions stay with the model.
- **Wider window sentences.** "on 26 May until 29 May" and "between 8 July and 10 August"
  add 2 cases. "nightly from 10pm on 13 July until 6am on 20 July" is the form the model
  itself reads both ways: a window in 238650, one continuous period in 249491.
- **A bare header anywhere in the text.** Nothing in the corpus needs it, and "until 5pm
  12/10/2026" in a sentence would open a block.
- **A plausibility gate on completions** (not before publication). 576 of rules-v2's 12,723
  completions precede publication, the re-stamped `start_date` family of data-quality.md, so
  the gate cannot tell a misread from those.

### What the model still gets

1,077 cases abstain: 668 state no end at all (investigations, standing notices), 157 are
lift notices the site ignores, and 252 state an end the rules cannot read: 67 Irish-only
completions, 64 other repeating forms, 38 day lists, 26 unparseable headers, 22 with two
candidates or an open midnight, 21 with an `until` not read in full, 14 with tanker hours
under an update. That last group is 1.2% of the corpus, between 0.7% and 1.7% of a month.

## The model's queue is only what needs a reader (2026-12-15)

After rules-v3 the model was still being sent 1,077 kinds of notice, and
only 296 of them hold anything to read. 624 are "we are investigating" texts with no time,
no date and no word an end could be stated with, and 157 are lift notices the site ignores.
The rules now answer the first group "no end stated" and the second is never queued, so what
waits on the model is what needs it: 33 notices on the day this was written, not 99.

### A text that states no end is answered `not_found`

`_states_no_end` is true when the plain text holds none of: a time of day (`_TIME`), a date
(`_DATE`), the repeating wording (`RECURRENCE_TEXT`), or a word in `END_WORD` (until, by,
estimated, expected, complete, finish, restored, returned, resolved, lifted, hours, days,
weekdays, "this afternoon", `17.30`, `1700hrs`, "5 o'clock", `go dtí`, `críoch`). Every end
class the prompt defines needs one of them: a completion and a scheduled end need a time of
day, a date-only end needs a date, a lift needs lift wording.

- 624 notices pass it: 558 investigations, 58 discolouration notices, 8 others. They are
  125 to 341 characters long and the only digits in them are reference numbers and Dublin
  postal districts.
- The model said `not_found` on 577 of the 577 that carry its record, equal on all seven
  fields, and on every older record of the same text (316 at prompt v2, 256 at v1). The other
  47 were waiting: run fresh through the model, it said `not_found` on 47 of 47.
- 28 of them are human-labelled `not_found`, all 28 correct. The rounds now replay at 93/93
  (81.6% coverage, was 77/77), 116/117 (97.5%, the miss is 231853 as before) and 120/120
  (100%).
- `uisce-eval-rules-shadow`: 11,067 of 11,468 answered (96.5%), 11,024 agree (99.61%), the
  same 43 disputes as rules-v3 and the same CSV.
- Rules coverage of the corpus is 19,957 of 20,410 (97.8%).

This reverses "Rules emit `not_found` for the 'we are investigating' template", rejected on
2026-08-21, and both of its reasons were engaged with. *It turns absence of a match into a
claim*: what was rejected was a template failing to match; this is a test for the things an
end is written with, and a text that fails to match any template still abstains. *It buys
nothing, the cases are cheap for the model*: the cost was never GPU seconds. These were 47
of the 99 waiting, and a waiting count that is mostly notices with nothing in them hides the
33 that matter.

`RULES_VERSION` stays `rules-v3`: no answer the rules gave changes, and an abstained case is
selected again on every run without a bump. A bump would restamp 19,333 records for nothing.
The 577 keep their model record (no backfill).

### A lift is never selected

`cases_needing_inference` skips the two lift categories (`LIFT_CATEGORIES`, now in
`config.py` with `LIFT_OF`), `--force` included, and `count_never_inferred` leaves them out
of the waiting count. The site drops a lift by its category and pairs it by its publication
time, so nothing reads an end extracted from one: the payload `build_site` returns is
identical with the 149 lift rows deleted from `inferred_cases`. 157 cases; 137 of the
model's 138 `lifted_immediate` answers were these. Records already in the JSONL stay.

### What it does to a build

Against copies of the release DB and the JSONL after rules-v3's run: 80 cases selected (99
before), 47 answered, **33 left for the model**. The build's never-inferred count goes from
79 to 24 (6 open) and its stale warning from 20 to 9. The site payload is identical before
and after: a `not_found` and a case never inferred read the same everywhere.

Of what the rules still abstain on, 296 notices need a reader (1.45% of the corpus), 20 to
50 a month.

### One command for the model's run

`scripts/infer-residue.sh` replaces the five steps in the README: it makes a throwaway
worktree of `origin/main`, fetches the release DB, starts LM Studio's server and loads the
model at 8,192 context through `lms` if they are not already up, runs `uisce-infer` and
`uisce-build-inferred`, commits the JSONL, rebases and pushes to `main`, and unloads only
what it loaded. `--dry-run` stops before the commit. A failed case still exits non-zero
after the rest is pushed. A dry run against `origin/main` on 2026-12-15 took 6 min 11 s for
155 notices, none failed.

### Rejected

- **Skip the no-end texts without writing a record.** They would be answered nowhere: not
  in the JSONL, not replayable against the labelled rounds, and indistinguishable in the
  table from a case nobody has looked at.
- **Match the investigation sentence.** The feed already writes it several ways ("We are
  currently investigating", "Repairs to a burst water main may cause", "A pump failure may
  cause"), and a template match is the claim the 2026-08-21 rejection was about.
- **Running in the caller's checkout.** It is the `git checkout main && git pull` of the
  old routine, and it fails on a dirty tree or another branch.

## The model runs in the data build (2026-12-15)

The notices the rules cannot read used to wait until someone ran the model
on the Mac, and the last wait was 22 days. The data build now reads them itself, on the
runner's CPU, with the same model file, for up to 30 minutes a build. The first notice of
a build takes 6.5 to 8.5 minutes and each one after it about 2, so a build should read a
dozen or so (not yet measured at 30). On a trial of 24 notices it gave the published answer on 24 of 24.

### What runs

After the rules step, `scripts/infer-on-runner.sh 30`. It asks `uisce-infer --count` what
waits and stops there when nothing does, downloading nothing. Otherwise it downloads
llama.cpp b12110 and the model file, checks each against a pinned sha256, serves the model
on the port `uisce-infer` already uses, and runs `uisce-infer` until 30 minutes have passed
since the script began. The build then goes on as it did, and its one commit carries both
halves.

### Three runs on `ubuntu-latest`

| run | runner | download | first notice | each after | answered |
|---|---|---|---|---|---|
| 49640112644, 24 sampled notices, no limit | EPYC 9V45, 4 vCPU | 41 s | 159 s | median 40 s, at most 72 s | 24 of 24, all identical to their published record on all seven fields |
| 49648118238, the step with a 9-minute limit | not recorded | 2 min 39 s | over 300 s, timed out | about 2.5 min | 2 of 33 |
| 49651094687, the step as built, 15 minutes in all | EPYC 9V74, 4 vCPU | 3 min 34 s | not timed | about 1.5 min | 6 of 33, cut at 15 min 0.7 s |

The first notice is the 3,000-token prompt read cold; every later one reuses it. The runs
differ three to four times over in speed, on the same runner label, and the download five
times over: a hosted runner is whatever machine is free. At the first run's pace the step
would read about 14.

### What it settles

- **The cut is the clock, not a count.** Thirty minutes for the script, downloads
  included, in a step limited to 32 and a job limited to 40 whose other steps take one to
  two. It was 15, 17 and 25 until 2026-12-16: see "Fifteen minutes was too few" below. A
  count would be ten notices on one runner and an hour on another.
- **It cannot fail the build.** The step is `continue-on-error`: a failed download, a
  checksum that does not match, a server that does not come up or a failed notice all
  leave the build to publish what it has. Each answer is written as it is made, so the cut
  loses only the notice in flight.
- **The record is stamped `gemma-4-12b-qat`, as LM Studio's are.** It is the same file by
  sha256, pinned to revision `9a527af2a40c` of `lmstudio-community/gemma-4-12B-it-QAT-GGUF`
  (`main` there was re-uploaded on 2026-07-20 and is another file), under the same prompt,
  and it gave the same answers. A name per runtime would make every record of the other
  one stale.
- **The request timeout went from 120 s to 600 s, then to 900 s.** The first call took
  159 s on one runner and over 300 s on another; at 300 s the second run threw its first
  five minutes away. In production it has taken up to 515 s, which left 600 s no margin.
- **`scripts/infer-residue.sh` stays**, for a backlog too large to wait out: the 33
  waiting today, or the one a new prompt version makes.

### Fifteen minutes was too few (2026-12-16)

The first six builds on `main`, each cut at 15 minutes:

| build (UTC) | runner | waiting | first notice | read |
|---|---|---|---|---|
| 15 Dec 22:22 | EPYC 7763 | 33 | 7 min 52 s | 4 |
| 16 Dec 00:35 | Xeon 8573C | 29 | 6 min 22 s | 6 |
| 16 Dec 02:57 | EPYC 9V74 | 23 | 8 min 33 s | 4 |
| 16 Dec 07:43 | EPYC 7763 | 19 | 8 min 28 s | 3 |
| 16 Dec 17:59 | EPYC 7763 | 20 | 8 min 35 s | 3 |
| 16 Dec 20:50 | Xeon 8573C | 17 | 6 min 28 s | 8 |

The limit had been sized on the first trial's 159 s for the first notice. In production it
takes 6.5 to 8.5 minutes, more than half of the 15, and a notice after it 1.5 to 2 minutes
(3 to 4 for the two over 4,000 characters). Four new ones arrived in one build, so a build
with no backlog at all needs about 15 minutes. The cold start is paid once, so the second
15 minutes should read about three times what the first do. Waiting and read are counted in
pins; pins of one event share one answer. The timings are from `inferred_at` in the
committed records: the step's own output was lost at the cut, being buffered, and is now
written unbuffered.

Not tried: fewer threads. The server runs four on what are two physical cores, and that
may be what the cold start costs; it needs a trial run to say.

### What it costs

A build with a notice waiting runs up to 30 minutes longer and downloads 7 GB from Hugging
Face; a build with none is unchanged. The repo is public, so the minutes are not metered.

### Rejected

- **Caching the model in Actions.** Saving it took 66 s, and one 6.6 GB entry is most of
  the repo's 10 GB. The download has since taken 41 s, 2 min 39 s and 3 min 34 s; a restore
  was never timed, and is the thing to measure if the download stays slow.
- **A limit inside `uisce-infer`** (`--model-minutes`, built and run in the second trial).
  It stops sending new notices but cannot stop the one in flight, so the step ran 13 of its
  14 minutes; `timeout` around the command is a wall.
- **A cap by `--limit`.** It cuts the list before the rules see it, and a count is not a
  time.
- **A workflow of its own.** A second writer of the JSONL on `main`, and a second fetch of
  the DB, for a step that needs both from the build it follows.
- **A scheduled run of the Mac script.** It runs only while the Mac is awake, which is the
  dependency this removes.

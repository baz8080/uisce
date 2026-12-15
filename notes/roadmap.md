# Roadmap

Follow-ups with no other home: work agreed and not started, checks that gate it, decisions
waiting on the owner, and re-measurements with a trigger. Settled decisions live in
CLAUDE.md's table and rejected ideas in the note that rejected them; this file holds neither.
When an entry closes, delete it here and put the outcome where it belongs.

Started 2026-09-05, from the follow-ups the nine PRs of the missing-features survey (#76 to
#84) and the notes left behind.

## Queued

1. **The water.ie deep link, everywhere it belongs.** #80 links each open notice's reference
   on the county pages to `https://wtr.ie/<reference>`, gated by `notice_url` (three letters,
   eight digits, after stripping the trailing space a few references carry). Still to do, once
   #80 to #83 have merged: open entries carry `url` so `incident()` in `site.html` links the
   reference in the county view, the national `#open` view and the day list from #81; the Atom
   entries gain `<link rel="related">`. The notice history and the area pages wait on the check
   below.
2. **The negative-span family reads "no end reported" in the histories.** 302 cases on the
   2026-09-05 release carry a completion update whose end precedes the re-stamped
   `start_date`, so `build.py` nulls the span and they carry no length. Their
   history rows and the app's end badge then say "no end reported" / "withdrawn without a
   completion update", which is false: the end was reported, the start was lost. Seven of
   them were also listed as open until the 2026-09-05 `is_open` change; now they read the
   same as the 295 closed ones. Wants a record field that says "completion reported, span
   unusable" and copy for it; a payload-shape guard in `tests/test_site.py` will fail when
   the key is added, which is the guard working.
3. **A day's notice list pushes the county tiles down.** Tapping a day in the county bar
   loads the history shard, and its list lands above the tiles: 0.1492 at 412 and 0.0328 at
   1366, on 3g, when it arrives more than 500ms after the tap (measured 2026-10-02, after the
   first-paint gate took the footer and area-view shifts to 0). The tiles are not replaced, so
   the browser counts them. Reserving the list's room is a layout decision, not a flag.

## Waiting on a check by hand

- **Does an old reference still resolve on wtr.ie?** Try one from May. The feed purged
  everything published before 8 August, and whether water.ie kept the pages decides whether
  closed rows, the notice history and the area pages get the link. The proxy blocks both hosts
  from a session, so this needs a browser.

## Decisions waiting on the owner

- **LLM prompt reads "until midnight on D" as the start of D.** Deferred by the owner on
  2026-09-24 and tracked in issue #102; a prompt change needs its own care. The prompt line `- 12 noon (12:00pm) is 12:00. 12
  midnight (12:00am) is 00:00.` (`inference.py`, PROMPT) makes gemma make the mistake
  rules-v2 fixed on 2026-09-24 (rules-vs-llm-end-times.md, "rules-v2"). On the 2026-09-23
  release, 16 published latest LLM records read a same-day "from X until midnight on D" as D
  00:00, all closed cases: 231693-231700 (eight pins of one event), 231812, 231853, 232292,
  232318, 238423, 240587, 240993, and 244597 (stale hash; "until midnight 23 September" with
  no "on"). Five more have no start and were read as D 00:00, where the rules now abstain:
  232219, 232957, 233026, 234332, 239927; 232957 and 234332 then end before their own
  publication. Proposed replacement for the line:

  > - 12 noon (12:00pm) is 12:00. Midnight (12am) is 00:00 on the day it begins, so "until
  >   midnight on 11 September" ends at 00:00 on 12 September: report local_date 2026-09-12.
  >   Only when the works start on the day before ("from 9pm on 21 May until 12am on 22 May")
  >   is the end the date as written, 2026-05-22 at 00:00.

  Order of work: (1) change the line and bump `PROMPT_VERSION` to 4 in one commit. (2) Run
  `uv run uisce-infer` by hand with LM Studio. The bump makes every record stale, rules ones
  included, so rules-v2 answers first everything it covers, replacing gemma records for the
  10,137 cases measured on 2026-09-24 (17 of them with a different answer), and the LLM gets
  the residue: 754 cases, 612 distinct descriptions on the 2026-09-23 release, about 40
  minutes at the corpus run's ~3.6 s a case. (3) Run the end-time eval, `uv run
  uisce-eval-replay --csv <round>` on all three labelled rounds, before committing the JSONL.
  Round 2 labels 231853 correct at 30 April 00:00, so a pv4 that reads it right scores a miss
  there; adjudicate that row in end-time-eval.md, never in the CSV. The same bump could say
  that an alternative supply's hours are not the works' end (239696-239698 read the tanker's
  23:59 as the end), measured on its own.
- **26 published model records misread a header rules-v3 reads.** 25 read a 24-hour time
  with a stray "am" as 1am (`15:38am` as 01:38), and 248777 reads `3in` as 03:00; ids and
  evidence in rules-vs-llm-end-times.md, "rules-v3" (2026-12-15). 13 end before their own
  publication, so their span is nulled; the other 13 report a completion 12 or 14 hours
  early. Their descriptions have not changed, so no run redoes them under the no-backfill
  rule. Two ways out: the `PROMPT_VERSION` bump of the entry above, which redoes everything
  rules first; or letting a rules answer replace a model record it disagrees with, which is a
  change to the no-backfill rule and would also replace the 17 of rules-v2.
- **The model on CPU in the data build.** Trialled 2026-12-15 on `ubuntu-latest` (4 vCPU
  EPYC, run 49640112644 on the branch `trial/cpu-model-ci`): the same GGUF through llama.cpp
  b12110 gave the published answer on 24 of 24 residue notices, all seven fields, across
  completions, schedules, windows and `not_found`. The first notice takes 159 s (the
  3,000-token prompt cold), each one after it a median 40 s and at most 72 s; the 7 GB file
  downloads in 41 s, so it needs no cache (saving one took 66 s). A build with one or two
  notices to read would run about 5 minutes longer, and today's 33 about 25 minutes once.
  The file is pinned to revision `9a527af2a40c` of `lmstudio-community/gemma-4-12B-it-QAT-GGUF`
  and its sha256: `main` there was re-uploaded on 2026-07-20 and is not the file the
  published records came from. Not built. What building it has to settle: a cap per build
  inside the job's 20-minute limit, that a failed download or a slow run never fails the
  build, and what a record made by this runtime is stamped with. A scheduled run of
  `scripts/infer-residue.sh` on the Mac is the other route, only while the Mac is awake.
- **`IGNORE_BOIL_NOTICES`.** Recommendation is to leave it off (boil-notices.md, re-measured
  2026-09-05): the two accruing notices and the one paired one are the live warnings the health
  marker exists for. The cost of leaving it off is 13 of 17 issue events excluded as stale
  when any of them may be a notice genuinely still standing; the feed cannot say which.

## Re-measure when

- **The letter's cuts**, in November 2027 against the release DB, and sooner only if a band
  holds nothing over a full year of months (statuspage-methodology.md, "Every supply notice
  per 100 km of main"). `uv run uisce-eval-grading` prints the letters, the bands holding
  nothing and, with `--cuts`, the mix under candidate cuts.
- **How notices are published**, if a finished month's national rate leaves 3 to 5.5 supply
  notices per 100 km: check whether a region changed how it announces works or
  investigations before reading the month as service. Not a reason to re-fit (owner,
  2026-11-23). The data build opens an issue when it happens (data-quality.md, "The build
  raises an issue for a purge, and for an odd month").
- **The zone pages' window**, on 2027-04-20, when the archive first holds twelve months:
  checkpoint C chose "since 20 April 2026" for an archive under a year
  (statuspage-methodology.md, "Zone pages"). Ask the owner whether the pages move to "in the
  past year".
- **Follow-ups after a stated completion**, 0 of 7,667 completion updates on 2026-09-05
  (statuspage-methodology.md, "The notice's own completion closes it"): the figure that makes
  a reported completion safe to close a case on. Re-run the segment check against the current
  release if a reader reports a live disruption missing from "Open now".
- **Scheduled ends passed while the feed says Open**, 133 of 562 on 2026-09-05. They stay
  listed as open because a schedule is a plan; a labelled sample showing announced ends are
  met reliably would let them close for display too.

- **Boil-notice pairing**, only if the feed starts publishing the issue and the lift for the
  same schemes (boil-notices.md). Do-not-consume: no case in the release carries either
  `consumption_notice_*` category since the purge, so that pairing runs in tests alone; reopen
  the staleness question if a notice's own text says lifted while `status` stays Open.
- **The index budget.** `data.js` is 212 KB after #82 against the 512 KB `INITIAL_BUDGET`
  for index.html plus data.js, and the months block grows with months × counties. When the
  build's `::warning::` fires, measure what grew before choosing the next cut. The inline
  first-render payload is one month of every county and does not grow with months, but its
  day arrays are 44% of it (frontend-notes.md, "The first render's data is inline").
- **A closure series**, if one is ever published from `closed_at`: record the build cadence
  beside the data so the series can be corrected rather than annotated (data-quality.md,
  "`closed_at` is a floor").

## Noted and not taken

- The health mark explains itself only through `title=`, which never fires on touch; it is
  generated markup the tests pin (frontend-notes.md, the iPhone review).
- A settlement that has never had a notice routes to its county from search. Routing it to
  the in-app view would say "nothing was ever published here", but the view needs a name
  shipped for it. Worth doing only if readers turn out to search for quiet towns
  (frontend-notes.md, "Two edges, both left as they are").
- `ul.areas` resets its own padding here; its promotion to statusui is tracked in esb's
  `notes/area-pages.md`.
- The day list (#81) is county-view only, and a recurring event matches every day of its span
  because the shard carries hours and span, not the windows. Both accepted; shipping the
  windows reopens the second (frontend-notes.md, "A day in the county bar lists its notices").

## Considered in the 2026-09-05 survey and not planned

A sort or ranking control (removed 2026-08-26 for the shared search box); pages for the 1,193
"Around ..." Electoral Divisions; any change to how a published number is computed.

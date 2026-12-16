# Pipeline dependencies

## `uisce-build-inferred` requires the local DB to be at least as fresh as the inference run

`data/inferred_end_times.jsonl` and `out/uisce.db` are two independently-evolving artifacts. The JSONL is produced by running `uisce-infer` against whatever `out/uisce.db` happened to be on disk at the time — often on a different machine, at a different point in the scrape history, than whatever `out/uisce.db` you currently have locally.

`inferred_cases.case_id` has a foreign key to `cases.id`, so `uisce-build-inferred` will fail if the JSONL references a `case_id` that isn't in your local `out/uisce.db` — e.g. if inference was run elsewhere against a later scrape than the DB you're building against. This showed up in practice: an inference run on a different machine referenced ~650 case_ids that a locally-downloaded release didn't have yet.

`uisce-build-inferred` (`src/uisce/build.py`) checks for this up front and fails with a clear message naming the missing case_id range, rather than a raw `sqlite3.IntegrityError`. The fix is always the same: get a DB that's at least as new as whatever the inference run used, e.g.:

```
scripts/fetch-db.sh
```

(defaults to the latest release; pass a specific tag if you know which one you need). There's no automatic reconciliation here on purpose — the inference run itself doesn't record which DB snapshot it used (see the description-hash discussion elsewhere in this repo's history for why the hash alone is enough for correctness, just not for provenance), so "grab the latest release" is the practical default rather than something that could be automated reliably.

## The mirror image: CI outran inference, and the un-inferred backlog was almost all *open* cases (until 2026-12-15)

Since 2026-12-15 the data build runs the model itself, after the text rules, for up to 30 minutes a build (rules-vs-llm-end-times.md, "The model runs in the data build"). Before that, CI ran the rules only, and the notices the rules could not read had no end time until someone ran the model by hand. What follows is that earlier state, measured on 2026-07-20. A backlog can still build up when more notices wait than one build reads in 30 minutes; `scripts/infer-residue.sh` clears a large one. A gap in the database table still does not mean the model has not run: the JSONL file is the truth, and the table is rebuilt from it.

The section above covers the DB being older than the inference run, which fails loudly. The reverse — the DB being *newer* — fails silently, and it distorts the status site.

CI (`.github/workflows/build.yml`) ran `uisce-pipeline` then `uisce-build-inferred` on a schedule. Until 2026-12-15 it did **not** run the model: that needed a local LLM, so it only happened when the operator ran it by hand. Every CI build therefore lands cases that have no row in `inferred_cases` at all, and the backlog grows until someone runs inference.

Measured on the 2026-07-20 snapshot:

- **183 of 8,075 cases have never been inferred** (2.3%).
- **179 of those 183 (98%) have `status = 'Open'`.**

The skew is structural, not coincidental: un-inferred cases are by definition the most recently downloaded, and recent cases are the ones still open. So the backlog is not a random 2% — it is concentrated almost entirely in the population the site treats as ongoing.

**Why that matters for the site.** A never-inferred case has no end signal by construction. Since 2026-10-06 that moves no letter (the count reads a notice's publication, not its end), but it still shows: an open never-inferred outage colours the day bars to "now", capped at 14 days, prints no "expected back by", and is missing from the month's median until it is inferred. On this snapshot **126 cases were running to "now" with `end_source` NULL for 121 of them** - running because inference had not run, not because anything was known to be ongoing. It lands on the newest month, which is the month a reader looks at first, and it is an artifact of pipeline scheduling rather than a modelling choice.

**Not fixed here, because the fix is a real decision.** The options are not equivalent:

- *Run inference before building the site* — correct but manual, and it re-couples the site build to a local LLM.
- *Don't accrue for never-inferred cases* — treats "we haven't looked yet" as "no disruption", which under-counts in the opposite direction and silently hides a growing backlog.
- *Surface the backlog* - show un-inferred open cases as a data-freshness caveat rather than silently folding them into the bars.

The first option was taken on 2026-12-15, automated: the data build runs the model before it builds the site (rules-vs-llm-end-times.md, "The model runs in the data build"). What was written before then: the third is the honest default and the cheapest, but it changes what the page claims, so it wants a deliberate choice rather than a drive-by patch. The decision itself is still open; as of 2026-07-20 the backlog is at least no longer invisible — `uisce-build-inferred` prints the never-inferred count (and how many are open) on every build, via `count_never_inferred` in `build.py`.

**Beware the phantom backlog (time was wasted on this once, 2026-07-20).** A gap in `inferred_cases` does *not* mean inference hasn't run. `uisce-infer` decides its work from the **JSONL** (latest description-hash + prompt-version per case), so after an inference run the JSONL is complete but your local `inferred_cases` table still reflects whenever `uisce-build-inferred` last ran against it — querying the table by hand at that point shows a "backlog" of cases that are in fact already inferred, while `uisce-infer` correctly reports nothing to do (its cache is the JSONL, and the descriptions haven't changed). A snapshot taken that day showed 56 "never-inferred" cases this way; all 56 were in the JSONL, and rebuilding the table closed the gap. The count printed by `uisce-build-inferred` is computed *after* the rebuild, so it never shows this artifact — it reports only the real backlog: cases with no JSONL record at all, i.e. scraped since the last `uisce-infer` run. Trust the printed count, not a hand query against a possibly-stale table.

Related but distinct (fixed 2026-07-20): open cases whose *extracted* end was nulled for preceding publication used to take the same accrue-to-now branch. Those are not a backlog problem — inference has run and the text says the works ended — and `site.py` now gives them a token footprint instead (`ended_by_publication`; see [data-quality.md](data-quality.md)). The accrue branch is left for cases with genuinely no signal, which is exactly the population the un-inferred backlog feeds.

**Update, 2026-08-21: CI now runs the rules half.** With extraction rules-first ([rules-vs-llm-end-times.md](rules-vs-llm-end-times.md)), `Build DB` runs `uisce-infer --rules-only` every build and commits the JSONL, so the never-inferred backlog is bounded to the abstentions (~7%) rather than every case scraped since the last manual run. The decision above is narrower as a result, not closed: the residue is still open cases accruing to now until someone runs the LLM.

**Update, 2026-12-15: the backlog is what needs a reader.** The rules answer a text that states no end, and lift notices are never selected ([rules-vs-llm-end-times.md](rules-vs-llm-end-times.md), "The model's queue is only what needs a reader"), so the never-inferred count is 20 to 50 notices a month, and `scripts/infer-residue.sh` is the whole manual run.

**Update, 2026-12-15: the build runs the model too.** The residue no longer waits for a person: the data build should read a dozen or so notices a build on the runner's CPU ([rules-vs-llm-end-times.md](rules-vs-llm-end-times.md), "The model runs in the data build"). The decision above is closed for the steady state; a backlog larger than that still takes `scripts/infer-residue.sh`.

## The site build is independent of the data build (2026-08-21)

Until 2026-08-21 the site was only deployed by the `Build DB` workflow, so a UI change waited for the next scheduled data build — up to ~6h. The site is a pure projection of the published release DB, so it now has its own workflow (`.github/workflows/pages.yml`, the same shape esb and lifts already used): it downloads the latest release and runs `uisce-site` on every push to `main`, on demand, and via `workflow_run` after each successful data build — the last because a push made with `GITHUB_TOKEN` fires no `push` event.

The one thing that had to move with it: the banner's "Updated N ago" used the build clock. Once the site can rebuild without new data, that stamp would reset on every UI push and the 24h "last build may have failed" warning — which exists to catch a dead data build — would be hidden by ordinary UI work. The banner now reads `data_as_of_iso`, which `site.py:data_horizon` takes from `MAX(cases.last_seen)`, i.e. the last time the pipeline read the feed; `generated` stays on the build clock for the footer. Same principle esb and lifts settled as "windows end at the collection horizon, not the build clock".

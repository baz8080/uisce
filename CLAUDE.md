# uisce

<!-- house-style:begin - managed by baz8080/baz8080-house-style; change it there, not here -->
@.house/CLAUDE.md
<!-- house-style:end -->

A static status site for Uisce Éireann water disruption notices, built from an ArcGIS feed.
`notes/` carries measured findings and settled decisions across 12 files, indexed in
`notes/README.md`, with retired text in `notes/archive/`. Too much to read wholesale, which is why
the decisions that bind are indexed here.

## The UI is shared — change it upstream

The tokens, base CSS, row/bar/card components and the JS helpers that uisce, esb and lifts
all use come from [`../statusui`](https://github.com/baz8080/statusui), a **uv git dependency
pinned in `uv.lock`** and inlined into every page at build by `statusui.assemble()`. Edit it
there, by PR. Its CI tests and builds this site with the change. After the merge, this site's
Build site workflow moves the pin. To try an unpushed change here,
`uv run --with-editable ../statusui uisce-site`. This
site's own rules are `src/uisce/site.css`, `bar.css` and the inline blocks in the three templates; the
shared/per-site rule is in statusui's CLAUDE.md.

## Before you change how any published number is computed

Read the relevant section of [notes/data-quality.md](notes/data-quality.md) and
[notes/statuspage-methodology.md](notes/statuspage-methodology.md) **first**. Most of the obvious
improvements to this codebase have already been measured and rejected, with the numbers written
down. Re-deriving one costs a session; shipping one costs the site's credibility.

## Settled — don't re-litigate without reading the linked section

Each of these was measured and closed on the date given. They can be reopened, but only by engaging
with the evidence that closed them.

| Decision | Where |
|---|---|
| `start_date` is re-stamped in place by the feed. Two rescue routes measured and closed; **taking the minimum recorded start is explicitly rejected** (backward re-stamps would inflate durations). Negative spans stay NULL. | data-quality.md — "Measured 2026-07-20: ends preceding publication are 532 cases" |
| A `start_date` before 2000 is a feed typo, refused by `plausible_start` wherever a start is read: no span is measured from it, the site dates the notice from `first_seen`, the rules lend no year from it. A bound relative to `first_seen` and a guard at ingest were measured and rejected. | data-quality.md - "A start typed into the wrong millennium" (2026-10-04) |
| A completion reported before the notice's own start still gets no length, but is counted as `completed_untimed_n` and said to be complete, never "no end reported". | data-quality.md - "A completion with no usable start is said to be one" (2026-12-24) |
| There is no better start basis in the feed than the publication timestamp. **Do not build the toggle.** | data-quality.md — "Resolved 2026-07-20" |
| The published median is notice → *observed* completion. Scheduled ends accrue disruption time but are excluded from the headline; pooling them dragged 17.0h to 9.3h. | statuspage-methodology.md — "The published time metric" (settled 2026-07-20) |
| The population estimate is gone from the code: no 500 m circle, imputed span, person-hours or availability. A pin is placed in the area of its **nearest Small Area centroid** within `PLACE_KM`, unplaced when that lies in another county; an event is named for the area most of its pins are in. The nearest *area* centroid (5 pages lost) and the nearest in-county Small Area (re-homes border pins) were measured and rejected. A notice with no usable end is a one-second token, counted in `no_end_n` and in no duration. | statuspage-methodology.md - "The estimate is removed" (2026-10-06) |
| A notice announcing a *repeating* window is a restriction whatever its title says — the same supply zone is published both ways. | statuspage-methodology.md — "A scheduled repeating window is a restriction" (2026-08-02) |
| Recurring windows are charged as hours inside the windows, not as continuous days. | statuspage-methodology.md — "Recurring windows cover hours, not days" (2026-08-01) |
| Only a window `_read_window` can honour stands in `event_windows`' vote - one refused wherever it is read must not beat a sibling's usable one, and the vote and the refusal read it through the same function so they cannot drift. The event **key** survives with a `None` value: it is also the recurrence signal, and dropping it would downgrade a nightly restriction to an outage. | data-quality.md - "A pin can report half a window" (2026-09-13) |
| The grade chips: **C alone takes dark lettering**, the other five carry white. B and D were dark-inked on 2026-08-18 on WCAG 2 alone, reversed 2026-08-30 once APCA showed dark ink on B at Lc 38.6 against white's 69.2. B is `--fair`, D is `--serious-deep`; no two of the six chips are closer than delta-E 20.2. Colours live in `../statusui`, guarded there by `test_fills_carry_the_lettering_set_on_them`. | frontend-notes.md - "Contrast pass 2026-08-18" and its 2026-08-30 amendment |
| An active boil-water / do-not-drink notice is a marker *beside* the grade, not a knock to it. | statuspage-methodology.md - "The health notice is a marker beside the grade, not inside it" (2026-08-02) |
| `lifted_immediate` lift records are excluded from site metrics (by category, unless `lifted_at` shows the case was the notice); its duration is NULL, never 0. A notice whose own text was overwritten with lift wording keeps its event. | end-time-eval.md - "Decision: `lifted_immediate` is excluded" (2026-07-18) |
| The feed lifts a boil or do-not-consume notice by **retitling the notice itself**, same id and `start_date`. `cases.lifted_at` (schema v5) stamps the build that saw it, and the site reads the case as the notice it was, ending there; `data/lifted_at.csv` holds the lifts from before the column. `IGNORE_BOIL_NOTICES` stays off for the live warnings' sake. | boil-notices.md - "The feed retitles the notice as its own lift" (2026-12-16) |
| An unlifted boil or do-not-consume notice **stays open and warns until the feed lifts, closes or drops it**, however old; what it charges is capped at 14 days, lifted or not. | boil-notices.md - "An unlifted notice stands until the feed lifts it" (2026-12-16) |
| Boil notices share the do-not-consume branch in `resolve_case`: a lift, else now, else a one-second token. `boil_notice_fate` is gone. | boil-notices.md - "Boil notices share the do-not-consume branch" (2027-01-01) |
| The notice title alone is not a reliable severity signal. | data-quality.md — "The notice title is not a reliable severity signal" (2026-08-02) |
| The `water_outage` feed flag cannot filter anything — it is set on 97% of cases. | data-quality.md — "`water_outage` flag is not a filter" |
| Neither feed health flag is a signal: both dropped from `classify`/`knocks_grade`, which read the category only. Text-gating them instead was measured and rejected. | data-quality.md — "The two health flags are not signals either" (2026-08-18) |
| Duration outliers are categorical, not statistical. The 14-day cap is a backstop, not the outlier strategy. | data-quality.md — "Duration outliers are categorical" |
| "We are investigating" reference pairing works but rescues almost nothing — not worth building. | data-quality.md — "'We are investigating' notices" (corrected 2026-07-20) |
| `closed_at` is a floor: short-lived cases are never observed open. Twice-daily builds are the settled cadence. | data-quality.md — "`closed_at` is a floor" (re-measured 2026-07-31) |
| The `replay_closed_at` dispatch input is gone: a dry run over all 75 releases found 0 values to stamp or change. The script stays for a DB restored from an older release, run by hand. | data-quality.md - "The replay has nothing left to recover" (2026-09-24) |
| Every data build publishes its **own release**, tagged `YYYY-MM-DD-HHMM` (UTC); `scripts/publish-db.sh` and `scripts/fetch-db.sh` are the only publish and download. Replacing the asset in a per-day release was rejected: `--clobber` deletes first, and a rename swap stranded releases in three ways. | data-quality.md - "One release per build" (2026-09-24) |
| A case the feed drops while `Open` is stamped `vanished_at` (schema v4) and is closed with no signal on the site, never `closed_at`; the stamp touches closed rows too. It is safe only behind the feed-count guard (`FEED_COUNT_TOLERANCE`), which refuses a short download before anything touches the DB, and behind the empty-download refusal. Paging is by `OBJECTID`, refused unless each page is strictly ascending. | data-quality.md - "cases that vanish while Open are stamped" (2026-09-05, amended 2026-09-24) |
| A feature with no pin (no `geometry`, or `"NaN"`) keeps the pin the DB last stored, or is set aside with a `::warning::` until the feed pins it. Nullable coordinates were rejected: not an additive migration. | data-quality.md - "A feature with no pin" (2026-09-24) |
| **A case is open only while nothing its own text has ended.** `is_open(row, now)` reads `status`, `vanished_at` and a passed *observed* end, decided once in `resolve_case` and carried on `Case.is_open` for every surface that says open. The close date follows the same reading: the notice's own completion, else `closed_at` (`closed_on`, 2026-09-24). The feed closes a case a median 72h after the notice reports completion; 216 of 562 `Open` cases were past one, 0 of 7,667 completions were ever followed up. Scheduled ends do not close a case for display. | statuspage-methodology.md - "The notice's own completion closes it" (2026-09-05) |
| gemma-4-12b-qat over qwen3.5-9b for end-time extraction; prompt version is at v3. | model-and-runtime-benchmarks.md, end-time-eval.md |
| Geography is CSO Census settlements, not the feed's `location` string (3,866 distinct values, fragments badly, carries no population). | statuspage-methodology.md — "The county drill-down" (2026-07-25) |
| Quality notices do not colour the day bars: removed server-side so a quality+restriction day falls through to the restriction; the healthmark, county tiles and county pages carry them. The bars use solid severity tokens, not opacity (measured contrast in the note); since 2026-10-06 an outage day takes one shade and a cell is `[severity]`, the population share gone; a ramp on a count was rejected. Sort control removed for the shared search box. | frontend-notes.md - "The design alignment pass" (2026-08-26) |
| 739 areas that name a place get a page at `a/<county>/<area>.html`; the 1,193 "Around …" Electoral Divisions, the 5 city `-rest` buckets and the unplaced ones do not, and there is deliberately **no notice-count floor** — a permalink that comes and goes is worse than a short one. The slug ships in the payload because `ui.js`'s `slug()` is not `statusui.slug()` and would 404 on 20 place names. | frontend-notes.md — "The area pages" (2026-08-26) |
| The county-page link sits under the county heading, not in the footer, and the overview row's `href` points at `c/<county>.html` rather than the hash. Wording is the same sentence esb uses, because the two pages stand in the same relation to their views; it is deliberately not "every notice ever recorded" — not because the page is short (the cap came off 2026-08-27) but because the *view* is one month at a time. lifts' names the address instead, because its page is the same content as its view. The area view's link names the address ("Permanent link to Abbeydorney") because its page is the same content as the view. | frontend-notes.md — "The county-page link came up out of the footer" (2026-08-26) |
| A search hit is an entry point, so it is a real link: an area hit goes to `a/<county>/<area>.html`, a county hit carries `c/<county>.html` in its `href` but keeps the click in the app. The `#area` view stays — it is the only surface the 1,221 pageless areas have — and the towns rows got the same href treatment. The index gate is the payload's `slug`, not `area_has_page` (904 eligible, 739 built) | frontend-notes.md — "Search reaches the area, not just its county" (2026-08-27) |
| The county page's meta description states the county's record, then names what the page holds, in that order — a snippet truncated mid-sentence must not read as an inventory | frontend-notes.md — "The county page's meta description had the same shape" (2026-08-26) |
| The county page lists **every** notice; `COUNTY_EVENTS_SHOWN`/`COUNTY_OPEN_SHOWN` are gone. A count was always a proxy for bytes and a bad one — if a bound is needed again, make it a byte budget. Measured 2026-09-05 on the 2026-09-04 release: Dublin 384 KB, Cork 336 KB, with the open notices' text; no byte budget yet. | frontend-notes.md — "The copy and consistency pass" (2026-08-27) |
| One name per thing: the directory is "every area with a notice" (never "in Ireland" — that was false), the app is "Co. X's interactive view" (never a map), a count reads `· N notices`, and every footer says "Source code · Privacy · not affiliated with Uisce Éireann." | frontend-notes.md — "One name per thing" (2026-08-27) |
| `base.css` resets margin, not padding, so a bare `<ul>` keeps the UA's 40px indent — `ul.notices`/`ul.areas` reset their own. Kept per-site, not promoted. | frontend-notes.md — "The 40px that nothing asked for" (2026-08-27) |
| The design layer (tokens, base CSS, row/bar/card, JS helpers) is shared with esb and lifts via `../statusui`, a **uv git dependency pinned in `uv.lock`**: edit upstream. Each site's Build site workflow then moves its pin, if the site's tests and build pass. Vendored copies were tried first and drifted within a day. `site.css` and the inline blocks are this site's own. | frontend-notes.md — "the vendored copy became a pinned uv git dependency" (2026-08-20); statusui's README for what is shared |
| End-time extraction is **rules first, LLM fallback**: `rules.py` answers the templated ~98% (99.99% corpus agreement, 0 wrong emissions on the labelled rounds, 0.6s vs ~11 GPU-hours) and abstains to the LLM for recurring windows outside the one standard sentence, lifts, Irish and everything ambiguous. An end the rules emit is only `completion_update`/`scheduled_end_with_time`; re-measure with `uv run uisce-eval-rules-shadow`. | rules-vs-llm-end-times.md (2026-08-21) |
| `towns` and `resolved` are the county view's data and ship per county in `t/<county>.js`; `data.js` carries months, open and top only (212 KB against 955 KB). `INITIAL_BUDGET` is 500 KB for index.html plus data.js (house sites rule 7): a ready PR's CI builds from the published DB and **fails** over it, the deploy only **warns** (amended 2026-12-16). Folding the breakdown into the history shard was rejected. | frontend-notes.md - "The county's own data left data.js" (2026-09-05) |
| rules-v2: "until midnight on D" after a start earlier on D ends at D+1 00:00, after a start the day before at D 00:00 only for a literal "12am on D", and otherwise the rules abstain. An `until` in a sentence about an alternative supply makes the rules abstain. An English completion below an Irish one of the same day is read; Irish alone still abstains. The LLM prompt still reads midnight as the start of D (issue #102). | rules-vs-llm-end-times.md - "rules-v2" (2026-09-24) |
| rules-v3: an update header is read without its asterisks where it opens the text or follows the Irish block; an hour from 13 to 23 with minutes and a stray "am" is the 24-hour time (the model read 25 of 53 as 1am); a works end beside tanker hours is read only where the notice has no update block; the one standard nightly or daily sentence is read with its window. Lift wording, Irish-only headers and wider window sentences were measured and left to the model. | rules-vs-llm-end-times.md - "rules-v3" (2026-12-15) |
| The model's queue is only what needs a reader: the rules answer `not_found` for a text with no time of day, date, repeating wording or end word (624 notices, the model agreed on 577 of 577), and a lift category is never selected (the site payload is identical without their rows). Failing to match a template still abstains. Skipping without a record and matching the investigation sentence were rejected. | rules-vs-llm-end-times.md - "The model's queue is only what needs a reader" (2026-12-15) |
| The data build reads what the rules abstain on itself: `scripts/infer-on-runner.sh` serves the same GGUF (pinned by revision and sha256) through llama.cpp on the runner's CPU for up to 30 minutes a build (15 read 3 to 8, the first notice taking 6.5 to 8.5 minutes), stamped `gemma-4-12b-qat` as LM Studio's records are (24 of 24 identical). The step cannot fail the build. An Actions cache, a count cap, a limit inside `uisce-infer` and a workflow of its own were rejected; `scripts/infer-residue.sh` stays for a large backlog. | rules-vs-llm-end-times.md - "The model runs in the data build" (2026-12-15) |
| CI runs `uisce-infer --rules-only` every data build and commits the JSONL to `main`; the LLM residue was run by hand until the row above. JSONL stays in this repo (`merge=union`) - a `uisce-data` repo and a release asset were both rejected. | rules-vs-llm-end-times.md - "CI runs the rules half" (2026-08-21) |
| The fourteen towns named for their county (Carlow, Sligo, Wexford ...) render one row under the county's, `Sligo` + `town`, reachable from the box. The index always carried them; the `name|county` dedup that hid them was fixed upstream in statusui and the pin moved in the same PR | frontend-notes.md - "Two edges, both left as they are", 2026-09-03 amendment |
| The index paints only its header until its first render has run: `<!--UI-WAIT-->` in the head, `data-wait` on `#overview` and the footer, released by `render()` and held while the open area or county view's own shard loads. `data.js` stays a trailing script; moving it, preloading it and reserving heights were measured and rejected | frontend-notes.md - "The first paint waits for the data" (2026-10-02) |
| `ul.notices > li` and `section[data-county]` skip layout and paint while off screen (`content-visibility: auto`), sized by content-box estimates and a per-section row count; `ul.areas li` is **not** given it (a multi-column list, 0.162 on an anchor jump), and the focus-ring clip margin stays, so all of it sits inside `@supports` for that margin (not Safari) | frontend-notes.md - "Long static lists skip what is off screen" (2026-10-02) |
| `index.html` inlines the first overview's data (`first_render_payload`: the newest month of every county, 18.4 KB raw / 1.8 KB gz) and `data.js`, still the complete payload, loads after the first render; the county and open views, and the overview on an older month, wait for it behind a `#waitview` note; a late or newer `data.js` is adopted, an older one is not. A rest-only `data.js` and a preload of it were measured and rejected | frontend-notes.md - "The first render's data is inline" (2026-10-02) |
| Store and compute in UTC; **months, day cells and every printed date are Dublin's**, cut at Dublin midnight held as a UTC instant (`local_midnight`, `local_date`). A month's cells come from `calendar.monthrange`, never from subtracting the bounds. | statuspage-methodology.md - "Months and days are Dublin's" (2026-10-07) |
| A county-month is dated by an event's earliest start, over `wsz.county_mains_km`. Only a month seen whole is lettered; "now" is the rolling `last_30` letter, not a part-month pace (a day-3 part-month letter matched the month-end one in 53 of 130). `outage_notices` (worst pin an outage) stays on a county-month for the median and the ten longest, with no rate or letter of its own. | statuspage-methodology.md - "Every supply notice per 100 km of main" (2026-11-23) |
| A pin's supply zone is a pure-Python winding number at build on `data/wsz.geojson`, stored nowhere. The boundaries are **not simplified** (the 3 MB budget was never measured against accuracy). A zone is tested by **ring direction over all its rings**, never part by part: the layer's GeoJSON exports most holes as parts of their own. The probe's 95.4% counted pins in those holes; the figure is 95.1%. A pin in two zones takes the smaller | statuspage-methodology.md - "Zone lookup" (2026-10-07) |
| Every zone in `wsz_mains.csv` has a page at `z/<name slug>.html`, notices or none, and the window is **"since 20 April 2026"** until the archive holds a year (checkpoint C). A notice is in every zone a pin of it falls in; supply notices (with how many were planned) and outages count by pin class, the median is the county's `completion_spans`, and no zone carries a rate or letter. Repeat spots: two or more outage notices within 200 m of one pin, greedy on a centre, named for the nearest Small Area's area. Out-of-zone notices are listed on `zones.html` by area | statuspage-methodology.md - "Zone pages" (2026-10-07) |
| The search box reaches a zone by its name (`[name, "z/<slug>.html"]` in `search.js`), and an area hit names the zones its pins fall in; the area page links them. No map. | frontend-notes.md - "Search reaches the zone" (2026-10-07) |
| "Which supply zone am I in?" reads the browser's location and tests it in the page against the unsimplified boundaries, shipped as half-degree cells `zs/<i>_<j>.js` by the build's own winding rule; the point is never sent, but the cell fetched places the reader in about 55 by 35 km. The tap-a-map (Leaflet, OSM tiles) was declined for it, and one file of every zone (2.85 MB gz) rejected | frontend-notes.md - "Which supply zone am I in?" (2026-10-07) |
| One name per thing: **"supply notices"** for what the letter counts, **"outage notices"** for what the median and the ten longest read; the red class is "Outage", the blue "Works". The page shows supply notices per 100 km of main, the letter and the outage median, and nothing from the population estimate: no availability, person-hours, people affected or radius, guarded by `TestThePagesSayTheCount`. The newest month reads `last_30`. `#top` is the ten **longest**: the events the month's observed median is taken over, at its hours, one with a pin cut at the cap carrying a "+"; person-hours, open notices, scheduled ends, uncapped spans and pin count were rejected (statuspage-methodology.md - "The estimate is removed"). An open notice prints the end it states as "expected back by". | frontend-notes.md - "The page counts notices" (2026-10-06) and "The page counts every supply notice" (2026-11-23) |
| Each area has a day bar and **no letter**: one row per month a notice covered, drawn from the history records by the county day list's own test (`from` to `end`), so it costs the payload nothing and every coloured day is a notice listed under it. A bar from the area's own pins (98.56% identical, 44 KB gzipped) and a row for every month were rejected. | frontend-notes.md - "The area's day bar" (2026-11-23) |
| **A supply notice is counted for the county its supply zone is run from**, where its main is counted, and for the county the feed names when no pin is in a zone (`counted_county`: most pins, the feed's county on a tie). It moved 265 of 12,783 notices and 18 of 156 letters by one; Meath went 25th to 24th. The lists, `outage_notices`, the median, the bar and the area pages stay with the feed's county, and the county page says how many of its notices count elsewhere. Leaving it, and splitting crossing zones' mains by Census population, were measured and rejected. | statuspage-methodology.md - "A notice counted by its zone's county" (2026-11-23) |
| The county bar is red when an outage notice stands anywhere in the county, and stays so: it disagrees with a rate by construction (38 of 67 A and B months red on half their days) and the page says what red means. Shading a day by places hit (48% of red county-days have one or two) and grading each day on the letter's cuts (57% within a band of the month's) were measured and rejected. | statuspage-methodology.md - "Every supply notice per 100 km of main" (2026-11-23) |
| **The letter counts every supply notice per 100 km of main**: events that are not quality notices, planned works included ("repairs are fair game", owner), `planned` split off by `work_type`. Cuts are **A below 2, B below 3, C below 4, D below 6, E below 8, F at 8**, fixed whole numbers re-fitted yearly; even steps and archive quantiles were declined. All 847 investigations count: pairing them off moves 5 of 156 letters. A re-cut of the outage count, a letter per zone, per area or on time to complete, and no letter at all were measured and rejected. Re-measure with `uv run uisce-eval-grading`. **Do not tune the letter to one county's reputation**: no figure the feed supports makes Kildare a bad county. | statuspage-methodology.md - "Every supply notice per 100 km of main" (2026-11-23); the letter it replaced is archive/outage-letter.md |
| `resolve_case` is not split, and `build_site`'s row pass feeds four grouped tallies; its per-county loop stays inline. `.house/style_check.py` checks short names on changed lines. | code-health.md - "`build_site`'s accumulators" and "Declined" (2026-12-11) |
| A purge (cases gone from the feed in one build, over the guard's 1%), an odd month (the newest finished month's national rate outside 3 to 5.5) and a torn line in the extraction log (skipped by every reader, 2026-12-16) are raised as **GitHub issues** by the data build's last step, `uisce-check`, once per occurrence: a title any issue already carries, open or closed, is skipped. A log `::warning::` (missed), failing the build and "none while one is open" were rejected. | data-quality.md - "The build raises an issue for a purge, and for an odd month" (2026-11-23) and its torn-line paragraph (2026-12-16) |
| The site explains in place only what a reader needs to read the page; the method is [docs/methodology.md](docs/methodology.md), its dated changes are [notes/changes.md](notes/changes.md), and the index footer keeps the letter key and a link. The group-scheme sentence lives on the zone directory and the zone finder, not the index. | frontend-notes.md - "The site explains less in place" (2026-12-16) |
| The site has a privacy page, `privacy.html`, linked from every footer's `Source code · Privacy` line and in the sitemap: no cookies or browser storage, GitHub hosts, Cloudflare's beacon counts, and the zone finder's fetch places a reader within about 55 by 35 km. It changes with anything that loads from another host or keeps data about a reader; the shared wording is statusui's, uisce's own is in `privacy.py`, and only `uisce-site --live` (the deploy) adds the counter | frontend-notes.md - "The site has a privacy page" (2026-12-16) |
| A notice that Uisce Éireann is **investigating reports of lost supply is an outage notice** (owner, 2026-11-23): red on the bars, in `outage_notices`, the median and the ten longest. It restated the median upward by 0.2h to 2.7h in each month from May to October and took the notices that never report an end to about one in ten. 201 of 847 are probably one incident published twice and are counted twice; pairing stays unbuilt. A display-only class of its own was rejected. | data-quality.md - "an investigation is an outage notice, and still is not paired" (2026-11-23) |

## Conventions

- **A signal trusted for the arithmetic is trusted for the display.** The site's own extracted
  end outranks the feed's `status` wherever the accrual already reads it; a badge, list, count or
  feed entry that reads `status` alone where the extraction contradicts it is a bug to fix, not a
  trade-off to record. Deferring one to the owner means measuring both sides first - how many
  cases the display gets wrong today, and how often the signal would get it wrong - and writing
  the numbers into the entry. The `is_open` row above is what an unmeasured deferral cost.
- **In short** is for a note section that explains something hard about water supply or how it
  is measured: what a notice's dates mean, when a notice counts as closed, what the letter counts.
  Such a section opens with an In short paragraph: the idea in everyday words, with its one
  load-bearing number, before the detail. Write it for an adult who does not know the code: no
  function, column or file names, and no trade words ("walking" the releases, "pin class") a
  reader would have to look up. A section about the code, the build or the pages (the style
  check, page speed, search) gets no In short: it opens with a plain paragraph. Never a
  paraphrase of the heading (owner, 2026-12-16).
- **The site explains in place only what a reader needs to read the page in front of them.**
  Method and caveats go in [docs/methodology.md](docs/methodology.md), linked; a change
  to how a number is computed updates that page and adds a dated entry to
  [notes/changes.md](notes/changes.md), which the site does not link.
  No "Simply put" or "In short" label on the site: a sentence that needs one is too long for
  where it stands.
- **Reader-facing text is written the way a person would explain it out loud** (owner,
  2026-12-16): short sentences, one idea each, everyday words. No stacked clauses ("counts for
  the county that runs its supply zone, where its water main is counted"), no "less any", and no
  colon or semicolon carrying half the sentence. An example gets its own sentence. This binds the
  site, `docs/methodology.md` and the README. Retired text moves to `notes/archive/`
  unedited, under a header saying what replaced it; a live note never presents a figure the site
  no longer publishes as current (an old effect may stay, dated, where it is the reason for a
  fix that stands), and `notes/README.md` indexes both.
- Decisions go in `notes/`, dated, with the rejected alternatives and their numbers. Add a row here
  when one closes something off — this file carries pointers only, never the rationale, or it
  becomes the thing it exists to fix.
- Follow-ups are GitHub issues, labelled as `.house/workflow/records.md` says; `data-check`
  is this repo's own, opened by `uisce-check`. When one closes, put the outcome where it belongs.
- Comments follow `.house/style/general.md`. Here, what the reader cannot see is usually the
  feed's behaviour: a re-stamped `start_date` or a `status` the extraction outranks.
- The repo's style check is `uv run python .house/style_check.py` and its tests `uv run pytest`, in the order
  `.house/style/python.md` gives. Names and layout follow `.house/style/`,
  with what uisce adds in [docs/code-style.md](docs/code-style.md). The payload-shape tests in
  `tests/test_site.py` are guards: when one fails because a key was added, that is the guard working.
- `data/eval/*.csv` is recorded data (`.house/style/writing.md`): never re-punctuated.
- The `cases` schema is declared once, as `CASE_COLUMNS` in `pipeline.py`. `create_db`,
  `DB_CASE_COLUMNS`, the `V1`/`REQUIRED` migration sets and the test fixtures all derive from it.
  Adding a column is one entry there plus a `MIGRATIONS` step and a `SCHEMA_VERSION` bump;
  `TestSchemaIsDeclaredOnce` fails if a second statement of the schema reappears.
- Migrations are additive nullable columns only; anything that rewrites data is a rebuild, and a
  rebuild costs the accumulated archive.

## Commands

```bash
uv run uisce-pipeline        # download the feed into out/uisce.db
uv run uisce-infer           # end-time extraction: rules first, LLM fallback; the data
                             # build runs both, scripts/infer-residue.sh a backlog
uv run uisce-build-inferred  # rebuild inferred_cases from the JSONL
uv run uisce-site            # build out/site/; only the deploy passes --live, which adds the visit counter
uv run uisce-eval-grading    # re-measure what the letter rests on; --cuts tries others
uv run uisce-check           # the data build's last step: findings for scripts/open-check-issues.sh
uv run python .house/style_check.py # short names, and comments that name a person and a date, on changed lines
uv run scripts/check-site.sh # fetch the DB, test and build the site (statusui's CI runs this too)
uv run pytest
```

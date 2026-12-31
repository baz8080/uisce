# uisce

**In short:** this project collects every water-supply notice Uisce Éireann publishes, keeps the ones later taken down, reads each notice for when the works ended, and builds a website that grades each county, month by month, on how many supply notices it had per 100 km of water main and how long an outage typically took to fix.

Download, transform, and geocode [Uisce Éireann](https://www.water.ie/) (Irish Water) supply and works notices, and read each notice's end time from its text with rules and a local LLM. The result is a single SQLite database, rebuilt by CI twice a day and published as a GitHub release, plus a statuspage-style static site with an A-F letter per county per month.

The [website that this repo generates](https://baz8080.github.io/uisce/) is rebuilt from the latest published DB after every data build and on every push to `main`, so a UI change is live in about a minute without waiting for the next data build.

**What the figures mean.** This project does not measure outage duration and cannot: the feed never records when supply was actually lost. What it measures is the span from **when a notice was published** to **the end that notice reports** (`notice_to_end_seconds`), and the site publishes the subset where that end is an observed "works are now complete" update rather than a schedule. That published median is a floor on true length. The letters count supply notices per 100 km of water main, planned works included; a notice that never reports an end (about one outage notice in ten) still counts as a notice and has no length. The site's method, for a reader, is [docs/methodology.md](docs/methodology.md); the measurements behind it are in [notes/data-quality.md](notes/data-quality.md) and [notes/statuspage-methodology.md](notes/statuspage-methodology.md).

## Just want the data?

Grab the latest `uisce.db` from [releases](https://github.com/baz8080/uisce/releases) - no setup needed:

```
scripts/fetch-db.sh
```

It wraps `gh release download --pattern uisce.db`; every data build publishes its own
release, so the latest one always holds a complete DB.

Tables:

* `cases` — one row per published notice pin (title, description, dates, status, impact flags, WGS84 coordinates). `work_category` is a slug normalised from the title (`burst_main`, `essential_works`, …); `work_type` (Planned/Unplanned) is taken from the feed but overridden for categories where the label is unambiguous (a burst main is never planned).
* `geocode_cache` — reverse-geocoded address per rounded coordinate
* `inferred_cases` — LLM-extracted end-time signal and computed `notice_to_end_seconds` per case

Before leaning on `start_date`/`end_date` or per-case counts, read [notes/data-quality.md](notes/data-quality.md) — several fields don't mean what they appear to mean.

The `cases` schema is declared once, in `create_db`, and stamped into `PRAGMA user_version` (`SCHEMA_VERSION`, currently 5). The published DB is downloaded and updated in place each build, so `check_schema_version` runs every time and carries older DBs forward via `MIGRATIONS`.

Migration is deliberately narrow: **additive nullable columns only**, which SQLite applies without rewriting a row. A DB missing any v1 column is refused with instructions to rebuild rather than migrated. That asymmetry is on purpose — the DB is an accumulating archive of a feed with no history, so a rebuild costs every case the feed no longer serves plus the geocode cache. Take a copy before rebuilding.

`cases.closed_at` (v2) records when a build **first observed** a case stop being `Open`. The feed publishes only current status, so this is the sole record of the transition. Three consequences for anyone querying it:

* It is observation time, not event time — resolution is the build cadence.
* `NULL` is ambiguous: either still open, or closed before the column existed (every case closed prior to v2). Pair it with `status` rather than reading `NULL` as open.
* It is a **floor**. Cases created and closed between two builds are never observed open, so no transition exists to record. Under the original Mon/Wed/Fri cadence that was 12% of newly-appearing cases (measured 2026-07-21); daily builds cut it to 1.9%, and the twice-daily cadence since 2026-07-31 to ~1.1% at best — the residual is Uisce Éireann's own administrative lag, which no build frequency can close. See [notes/data-quality.md](notes/data-quality.md).

If the DB is ever restored from an older release, `uisce-replay-closed-at` re-stamps the transitions the published release snapshots can see (each is a full DB). It recovers the same measurement the live path makes, never overwrites an existing stamp, and is idempotent. A dry run on 2026-09-24 found nothing left to recover on the live DB, so it is run by hand only, against a directory of downloaded snapshots named `<release-tag>.db`:

```sh
uv run uisce-replay-closed-at --snapshots snaps          # dry run
uv run uisce-replay-closed-at --snapshots snaps --write
```

`cases.first_start_date` (v3) stamps the `start_date` seen on the **first download** of a case and never advances it — the feed re-stamps `start_date` in place, so the original is otherwise lost. It is first-observed, not earliest-seen, and nothing computes a published number from it yet; it is an instrument accumulating history. See [notes/data-quality.md](notes/data-quality.md).

`cases.vanished_at` (v4) stamps the first build that found a case missing from the feed, and is cleared if it returns. A case dropped while `Open` never sends the transition `closed_at` records, so this is its only close: the site treats such a case as closed with no end signal. The stamp is only trusted because the pipeline first checks the download against the feed's own count (`returnCountOnly`) and refuses a short one. See [notes/data-quality.md](notes/data-quality.md) ("Cases that vanish from the feed").

`cases.lifted_at` (v5) stamps the first build that found a boil or do-not-consume notice retitled as its own lift, and is cleared if it is issued again. The feed edits the notice in place and leaves `start_date` at the issue, so this is the only record of when it was lifted. `data/lifted_at.csv` holds the lifts from before the column; `uv run uisce-replay-lifted-at --snapshots snaps` rebuilds it from the same downloaded releases. See [notes/boil-notices.md](notes/boil-notices.md) ("The feed retitles the notice as its own lift").

## Running it yourself

Requirements: [uv](https://docs.astral.sh/uv/) (any recent version; it manages Python itself) and, for the geocoding step, a free [LocationIQ](https://locationiq.com/) API key.

```
git clone https://github.com/baz8080/uisce
cd uisce
uv sync
echo 'LOCATIONIQ_API_KEY=your_key_here' > .env
uv run uisce-pipeline
```

`uisce-pipeline` downloads all cases from the ArcGIS feed, maps and geocodes them, and builds `out/uisce.db`. Geocoding results are cached in the DB, so the first run makes one LocationIQ request per unique coordinate (rate limited to 1/s — expect a couple of hours from scratch) and later runs only geocode new coordinates. Start from a released DB (see above) to skip most of that.

Two options for working without the paid geocoding step:

* `uisce-pipeline --skip-geocode` — refresh cases from the ArcGIS feed but skip LocationIQ; new coordinates get placeholder geocode rows (retried on the next real run). Handy for seeing the current source data quickly. Don't publish the result — those cases have no location yet.
* `uisce-backfill` - re-derive the computed columns (trimmed title, `lifted_at`, `work_category`, `work_type`, `reduced_pressure`) on the existing `out/uisce.db` with no network at all. Run it after editing the category rules to re-apply them to data you've already downloaded.

## Building the status site

```
uv run uisce-site
```

Reads `out/uisce.db` and writes a fully static site to `out/site/` (serve it with any file server, e.g. `python -m http.server -d out/site`, or just open `index.html`; it needs no server). Per county and month it shows day-by-day status bars, the supply notices published per 100 km of water main with an A-F letter cut on that count, and the typical time from an outage notice to "works complete". Every notice that warns of a supply disruption counts towards the letter, planned works and restrictions included; only outage notices (bursts, plant/reservoir/pump interruptions, unplanned repairs, reported losses under investigation) feed the typical time, and discolouration and drinking-water notices are shown but never counted. `#top` lists the ten longest outages of each finished month.

Clicking a county drills into it (`#county/Kildare`): the notice counts per **named area**, plus the cases open right now grouped by area and the cases observed to close that month. There are no letter grades at that level: a letter needs a length of main, which Uisce Éireann publishes by supply zone, not by town.

Every pin lands in one of three kinds of area, all of them Census geography:

* the **settlement** of the Census Small Area nearest the pin, so `Newbridge`, `Mount Carmel, Newbridge` and `Newbridge,` collapse onto one row with a real population;
* a **Local Electoral Area**, where the settlement is too big to read as one row — the Census counts a city and its suburbs as a single settlement, and `Dublin city and suburbs` is one area of 1.26 million that held 83% of Dublin's cases. Splitting the five agglomerations over 50,000 turns Dublin into 40 rows. Be warned that LEA names are electoral compounds rather than the names people use: `Clontarf` and `Dundrum` read naturally, `Kimmage-Rathmines` does not;
* **`Around <Electoral Division>`** for the ~40% of cases outside any settlement, since most of the network runs between towns rather than through one. The prefix matters: a rural Electoral Division is the parish *around* the town it is named for, and that town has its own row.

The placement uses each Census 2022 Small Area's centroid, population and the area it belongs to (`data/sa_towns.csv`, committed; regenerate with `uv run uisce-fetch-towns`). All of it comes from attributes on the CSO Small Area layer, so the area populations reproduce every published Census settlement figure exactly. Before reading too much into the numbers, see the notes:

* [notes/statuspage-methodology.md](notes/statuspage-methodology.md) — every modelling decision and its rationale
* [notes/water-sla-benchmarks.md](notes/water-sla-benchmarks.md) — Ofwat/CRU service levels and why the grades can't borrow them
* [notes/population-data-sources.md](notes/population-data-sources.md) — the CSO/Tailte open-data join
* [notes/data-quality.md](notes/data-quality.md) — what the source fields actually mean

## Running inference locally

Duration inference reads each notice and extracts the end-time signal: CPU rules first (`src/uisce/rules.py`, which answer about 98% of notices), falling back to a local model (currently `gemma-4-12b-qat`) behind an OpenAI-compatible API, e.g. [LM Studio](https://lmstudio.ai/), for everything the rules abstain on. See [notes/rules-vs-llm-end-times.md](notes/rules-vs-llm-end-times.md) for the measurements behind the split.

The data build runs both halves: the rules (`uisce-infer --rules-only`), then the model on the runner's CPU for what they abstain on (`scripts/infer-on-runner.sh`): recurring windows, Irish, the ambiguous rest, 20 to 50 notices a month. A local run is for a backlog too large to wait out (a build should read a dozen or so):

```bash
scripts/infer-residue.sh
```

It runs from any checkout, in a throwaway worktree of `origin/main`: it fetches the latest release DB, starts LM Studio's server and loads the model through `lms` if they are not already up, runs `uisce-infer` and `uisce-build-inferred`, then commits `data/inferred_end_times.jsonl` and pushes it to `main`. `--dry-run` stops before the commit; anything else is passed to `uisce-infer`.

## Layout

**[notes/how-it-works.md](notes/how-it-works.md) is the orientation map** — the four flows, what each module owns, and where to go to change a given thing. Start there when picking the project back up.

```
src/uisce/
  pipeline.py    download, map, geocode, load cases   (uisce-pipeline)
  inference.py   end-time extraction to JSONL:         (uisce-infer)
                 rules first, LLM fallback
  rules.py       CPU rules for the templated majority
  build.py       build inferred_cases from the JSONL   (uisce-build-inferred)
  site.py        generate the static status site       (uisce-site)
  towns.py       Small Areas, their centroids and      (uisce-fetch-towns)
                 populations, mapped to named areas
  wsz.py         km of water main per supply zone,     (uisce-fetch-wsz)
                 summed per county
  site.html      front end copied into out/site/
  config.py      shared paths, constants, HTTP session
tests/           pytest suite (no network access needed)
notes/           how it works, decisions and measurements; notes/README.md indexes them
```

The commands are console entry points declared in `pyproject.toml`; run them from the repo root, since data paths (`out/`, `data/`) are relative.

## Development

```
uv sync --group dev
uv run ruff format --check
uv run ruff check
uv run python .house/style_check.py
uv run pytest
```

Names and layout follow the house pages in [.house/style/](.house/style/), with what uisce adds in [docs/code-style.md](docs/code-style.md).

CI lints and tests on every push. The `Build DB` workflow runs the pipeline twice a day and publishes the refreshed DB as a release; the `Build site` workflow then rebuilds the site from it, and also runs on every push to `main` so UI changes deploy on their own. The freshness banner reads the DB's last feed sighting (`data_as_of_iso`), not the site build's clock, so a UI-only deploy cannot mask a failed data build. The cadence is not just freshness: the gap between builds is the resolution of `cases.closed_at`, and a case that opens and closes within one gap is never observed open at all — see [notes/data-quality.md](notes/data-quality.md) ("Twice-daily builds: why, and why not three") for the measured tradeoff.

## Interesting APIs

* features - https://services2.arcgis.com/OqejhVam51LdtxGa/arcgis/rest/services/WaterAdvisoryCR021_DeptView/FeatureServer/0/?f=json
* count - https://services2.arcgis.com/OqejhVam51LdtxGa/arcgis/rest/services/WaterAdvisoryCR021_DeptView/FeatureServer/0/query?where=1%3D1&returnCountOnly=true&f=json

## License

[Apache 2.0](LICENSE)

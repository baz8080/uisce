# Code health

How the code is kept readable, what was measured before the first cleanup, and which cleanups
were declined. The rules themselves are the house pages in [../.house/style/](../.house/style/),
with what uisce adds in [../docs/code-style.md](../docs/code-style.md).

## The house style (2026-12-15)

The style rules, ruff settings and review skills are now one copy shared with
Barry's other repos, synced into `.house/` from baz8080/baz8080-house-style and checked by
`.house/verify.py`. Lines went from 100 to 120 columns, and ruff gained the B, C4 and UP rules.

- The second format pass rewrote 34 files and is in `.git-blame-ignore-revs`.
- The new rules found 34: 18 UP017, 8 B905, 7 C408, 1 C420. Each `zip()` pairs sequences of
  equal length by construction: seven now carry `strict=True`, and `wsz.edges` became
  `pairwise(ring + ring[:1])`. The legend guard in `test_settled_guards.py` had relied on the
  truncation to skip F and zips `items[:-1]`.
- `uisce-check-style` now allows `ts` and `z`, as house rule 1 does. The shared
  `.house/style_check.py` replaced it on 2026-12-23.
- `docs/code-style.md` holds only uisce's additions; CLAUDE.md lost the comment and punctuation
  rules the house pages carry.

## The first cleanup (2026-12-11)

The code was reformatted once, a check now refuses new short names on the lines
a branch changes, the short names already there were renamed, and the two longest functions
were split. None of it changed what the site publishes: a site built from the 2026-12-11
release with the clock frozen and `PYTHONHASHSEED=0` is byte-identical before and after, all
1,683 files.

Measured on `main` at `a74f9ac` before starting:

- 24 app functions over 50 lines and none in the tests; `build_site` 313, `write_site` 276,
  `resolve_case` 143.
- No formatter: `ruff format` rewrote 37 of 43 files, about 4,400 lines.
- One-letter names outside comprehensions and lambdas: 103 in app code, 31 in tests; two-letter
  codes led by `ym` (20), `ns` (8), `iv` (4).
- Two pairs of functions shared a name and did different jobs: `load_cases` (pipeline writes,
  site reads) and `_plain` (build lowercases, rules does not).
- Comments were 8% of the bytes and the dated ones point at `notes/`, so no comment sweep.
- `site.css` and `bar.css` are 98 lines; the scale and shared looks are in `statusui`, so no CSS
  pass.

What was done: the format pass (in `.git-blame-ignore-revs`), `uisce-check-style` in CI and as
a Claude Code edit hook, `store_cases`/`select_cases` and `_lowered_text`/`_plain_text`, the
renames, `write_site` split to 102 lines and `build_site` to 256.

To reproduce the byte-identical build: two builds of unchanged code already differ, in key
order (string hashing is seeded per process) and in "52.5h so far" (the clock). Fix both
(`PYTHONHASHSEED=0` and a `datetime.now` that returns one instant) and two builds of `main`
match exactly.

### The inline JS (2026-12-11)

The one-letter names in `site.html`'s script, `areas.html`'s and `zonefind.js` went the same
way, renamed with `eslint-scope` and checked by the same two tests: blanked ASTs identical, and
every identifier resolving to the same declaration as before (that check caught `n` to `shown`
in `areas.html`, which an inner `let shown` would have captured). The page's globals got names
too, `D` to `data` and `go` to `navigate` among them; `pl` became `wordFor`, not `plural`,
because statusui's bundle declares a `plural` of its own that does something else, and
`test_ui_globals` refused the clash. The notice records are `record`, not `event`, which in
the same templates' `onclick` text is the DOM's. `li` stays: it is the element it names. Only the three
pages that inline these scripts changed in the build, and both builds, driven through the same
steps in Chromium, showed the same text on every view.

### `build_site`'s accumulators (2026-12-11)

The row pass now feeds four small objects instead of about fifteen collections: `_Events`
(meta, intervals, open wording, pin tags, recurrence), `_Places` (the area each pin is placed
in), `_ZoneTally` (the zone each pin falls in, and the zone payload, which as a method takes 6
parameters where a helper would have taken 15) and `_National` (each month's spans). The loop
body is five lines and `build_site` is 153 lines, from 256. Each object's `add` touches only
its own state, so the order of the work per row is unchanged. The site built from the
2026-12-11 and 2026-11-12 releases is byte-identical before and after, build logs included.

### Declined

- **Splitting `resolve_case`.** 156 lines, of which 93 are code and about 30 of those its two
  `Case(...)` constructions; the rest is docstring and the comments that record why each branch
  is as it is. Its three branches share some ten mutable locals (`has_end`, `observed_end`,
  `open_now`, `in_force`, `end`, `closed_by`, `capped` ...), so any helper would take and return
  six or more of them, which reads worse than the branches do, on the function that decides
  whether a case is open.
- **Splitting `build_site` further by moves.** What was left was one pass over the rows feeding
  about fifteen collections, which split only by grouping them; that was done next (below).
- **The per-county loop as a helper.** It reads a dozen of `build_site`'s values (the supply
  counts, the window bounds, the mains, the national tally, the places), so a helper would take
  them all as parameters. Left in place.
- **`x` and `y` renamed.** They are plane coordinates in a winding-number test beside `x0`, `y0`,
  `x1`, `y1`; the check allows them.

# Code style

Adds to `.house/style/`. Everything there applies.

## Shared helpers

Look here before writing one:

- `plausible_start` in `config.py`: the one test of whether a `start_date` can be read at all.
- `local_midnight` and `local_date` in `site.py`: Dublin's day boundaries held as UTC instants.
- `county_slug` in `site.py` for page paths. `statusui.slug()` and `ui.js`'s `slug()` differ, so a
  page's slug ships in the payload rather than being worked out again in the browser.
- `html.escape` for every value put into a page.
- The tokens, base CSS, row/bar/card components and the JS helpers come from `statusui` (see
  CLAUDE.md, "The UI is shared").

## CSS

- Colours are `statusui`'s custom properties: `--page`, `--surface`, `--ink`, `--ink-2`, `--muted`,
  `--border`, `--grid`, `--cell-empty`, and the severity set `--good`, `--fair`, `--maint`,
  `--warning`, `--serious`, `--serious-deep`, `--severe`, `--critical` with their `-text` forms.
  A new colour is added there, not here.
- There is no spacing scale: `site.css` and `bar.css` use pixel values. Take a size from a
  neighbouring rule that does the same job rather than inventing one.

## Owner's rules

- Rule 1 (names): `xs` and `ys` are lists of plane coordinates and are fine, as are the words
  `ok`, `io`, `ui`, `to`, `at` and `on`. A year-month key is `month_key`, never `ym`.

## What `uisce-check-style` cannot see

It reads only the Python lines a branch adds or changes, and it also refuses an em dash in a new
comment. It does not look at:

- JS, CSS or the HTML templates;
- names bound inside a comprehension or lambda, which it skips on purpose, however long the
  comprehension runs;
- two-letter codes in strings and test fixtures, or names it lists as words;
- an em dash in a docstring or a string, since it reads comments only;
- function length, or a helper written again beside the one above.

Those are left to `/simplify` in review.

A Claude Code hook (`.claude/settings.json`) formats each Python file after an edit and runs the
check on it.

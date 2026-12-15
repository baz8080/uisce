# Code style

Adds to `.house/style/`. Everything there applies.

## Shared helpers

Look here before writing one. All are in `site.py` unless named otherwise.

- Start dates: `plausible_start` in `config.py` decides whether a `start_date` can be read at all;
  `publication` and `measured_span` are the readings built on it.
- Dates: `parse_dt` turns ISO text into a UTC instant; `local_date`, `local_midnight`,
  `month_bounds` and `month_list` cut at Dublin's midnight.
- Page paths: `area_path`, `zone_path` and `county_slug`. A place name is slugged by
  `statusui.slug`, never by a new slugger.
- `notice_url` for the link to a notice on water.ie; `html.escape` for every value put into a page.

## CSS

- Colours are `statusui`'s custom properties, in its `base.css`. A new colour is added there.
- `html-css.md` CSS rule 2 asks for a spacing scale, and uisce has none: `site.css` and `bar.css`
  use pixel values. Take a size from a neighbouring rule that does the same job.

## Owner's rules

- Rule 1 (names): the two-letter words in `TWO_LETTER_WORDS` in `style.py` (`on`, `ok`, `io`,
  `ui`, `to`, `at`, `os`, `re` beyond the house list) read as the word itself, and `xs` and `ys`
  are the coordinate lists of a zone's bounding box, so all are allowed. A year-month key is
  `month_key`.

## `uisce-check-style`

It also refuses an em dash in a new comment, and `--base <rev>` overrides its base. It cannot see:

- JS, CSS or the HTML templates;
- names bound inside a comprehension or lambda, however long the comprehension runs;
- an em dash in a docstring or a string.

What no check sees (codes in strings, function length, a helper written again) is left to
`/simplify`, as `.house/style/general.md` says.

The edit hook that runs it is in `.claude/settings.json`.

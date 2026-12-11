# Code style

The rules for Python in `src/` and `tests/`. Comments, punctuation and where decisions go are in
`CLAUDE.md` ("Conventions", "Punctuation") and are not repeated here.

## The rules

1. **Names say what a thing is.** No one-letter names outside a comprehension or a lambda;
   counters and scan positions (`i`, `j`, `k`) and plane coordinates (`x`, `y`, `xs`, `ys`) are
   fine. Two-letter codes are out too: `ym` is `month_key`, `ns` is `namespaces`, `iv` is
   `intervals`. Short words that are the word itself (`db`, `id`, `lo`, `hi`, `km`, `tz`, `on`)
   and coordinate pairs (`x0`, `y1`) are fine. Functions are named for what they return or do.
2. **One name, one job.** Two functions with one name must do the same thing. Look for a helper
   before writing one: `plausible_start` in `config.py`, `local_midnight` and `local_date` in
   `site.py`, and the UI helpers in `statusui`.
3. **A function fits a screen**, about 50 lines. Pull steps out under names that read as an
   outline of the function they came from.
4. **ruff format owns layout.** One thing per line; don't pack logic into one long expression.
5. **No dead code**, stale comments or commented-out code.

Tidy the lines a change touches, not the whole file. When a fix touches a line that breaks rule 1,
rename the name everywhere it is used, in the same change.

## What checks it

- `uv run ruff format --check` in CI, before `ruff check`. The commit that first formatted the
  repo is in `.git-blame-ignore-revs`; run `git config blame.ignoreRevsFile .git-blame-ignore-revs`
  once to skip it in `git blame`.
- `uv run uisce-check-style` refuses, on lines the branch adds or changes only: a short name as
  in rule 1, a comment naming a person and a date, and an em dash in a comment. Base: the merge's
  first parent in a PR's CI run, else the merge-base with the newer of `main` and `origin/main`;
  `--base <rev>` overrides it. Exit 1 on findings, 2 when it could not look.
- A Claude Code hook (`.claude/settings.json`) formats each Python file after an edit and runs the
  same check on it.

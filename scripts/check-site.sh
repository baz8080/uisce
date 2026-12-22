#!/usr/bin/env bash
# Tests the site and builds it on current data.
# usage: uv run scripts/check-site.sh [uisce-site arguments]
# The Build site workflow runs this before taking a new statusui. statusui's CI runs it too,
# with its own copy of statusui, so don't put `uv run` in front of the commands here.
set -euo pipefail

scripts/fetch-db.sh
pytest -q
uisce-site "$@"

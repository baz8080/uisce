#!/usr/bin/env bash
# Tests the site and builds it on current data. Run by this repo's Build site workflow before
# it takes a new statusui, and by statusui's CI: uv run scripts/check-site.sh [uisce-site arguments]
# The commands are bare so that statusui's CI can run them with its own copy of statusui.
set -euo pipefail

scripts/fetch-db.sh
pytest -q
uisce-site "$@"

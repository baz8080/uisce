#!/usr/bin/env bash
# Send the notices the rules abstain on to the local model and push its answers
# to main. Works from any checkout on any branch: the run happens in a throwaway
# worktree of origin/main, so nothing here is touched.
# usage: scripts/infer-residue.sh [--dry-run] [uisce-infer arguments]
#   --dry-run  do everything but commit and push
set -euo pipefail

MODEL="google/gemma-4-12b-qat"
# prompt v3 is ~3,000 tokens; LM Studio's default context truncates the answer
CONTEXT=8192
SERVER="http://localhost:1234/v1/models"
JSONL="data/inferred_end_times.jsonl"

dry_run=false
if [ "${1:-}" = "--dry-run" ]; then
  dry_run=true
  shift
fi

export PATH="$HOME/.lmstudio/bin:$PATH"
for tool in git gh uv lms curl; do
  command -v "$tool" >/dev/null || { echo "$tool is not on PATH" >&2; exit 1; }
done

repo="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
scratch="$(mktemp -d)"
work="$scratch/uisce"
started_server=false
loaded_model=false
unpushed=false

cleanup() {
  # only what this run started: a model or server already up is someone's session
  if $loaded_model; then lms unload "$MODEL" >/dev/null 2>&1 || true; fi
  if $started_server; then lms server stop >/dev/null 2>&1 || true; fi
  if $unpushed; then
    # the answers took the model minutes: leave them where a push can be retried
    echo "not pushed. The commit is in $work: git -C $work push origin HEAD:main" >&2
    return
  fi
  git -C "$repo" worktree remove --force "$work" 2>/dev/null || true
  rm -rf "$scratch"
}
trap cleanup EXIT

git -C "$repo" fetch -q origin main
git -C "$repo" worktree add -q --detach "$work" origin/main
cd "$work"

scripts/fetch-db.sh

if ! curl -fs -o /dev/null "$SERVER"; then
  lms server start
  started_server=true
fi
# A model someone already loaded is used as it is, at the context they gave it.
running_models="$(lms ps --json)"
if ! grep -q "\"$MODEL\"" <<<"$running_models"; then
  lms load "$MODEL" --context-length "$CONTEXT" --yes
  loaded_model=true
fi

# A failed case writes no record: keep the answers that did land, and say so last.
failed=0
uv run uisce-infer "$@" || failed=$?
# refuses a JSONL naming a case the DB lacks, before it reaches main; a torn line
# is skipped and raised by uisce-check, not refused
uv run uisce-build-inferred

git add "$JSONL"
if git diff --cached --quiet; then
  echo "no new inferences to commit"
elif $dry_run; then
  git diff --cached --numstat
  echo "dry run: nothing committed"
else
  git commit -q -m "Infer end times by the model, $(date -u +%Y-%m-%d) run"
  unpushed=true
  # CI may have appended since the fetch; .gitattributes merges the two appends
  git fetch -q origin main
  git rebase -q FETCH_HEAD
  git push -q origin HEAD:main
  unpushed=false
  echo "pushed $(git rev-parse --short HEAD) to main"
fi
exit "$failed"

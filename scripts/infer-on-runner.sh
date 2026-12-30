#!/usr/bin/env bash
# Read the notices the rules abstain on with the same model, on this machine's
# CPU: llama.cpp's server stands in for LM Studio on the port uisce-infer uses.
# For the data build's Linux runner; on the Mac use scripts/infer-residue.sh.
# usage: scripts/infer-on-runner.sh [MINUTES]
#   MINUTES  how long the whole run may take, downloads included (default 30)
set -euo pipefail

deadline=$((SECONDS + 60 * ${1:-30}))

LLAMA_TAG="b12110"
LLAMA_SHA256="368227edcc229be5f9bed16a2223d79b5e41d0ac2e19bcf5825e82291c060e55"
MODEL_REPO="lmstudio-community/gemma-4-12B-it-QAT-GGUF"
# The file the published records were made with: the repo's main was re-uploaded since.
MODEL_REVISION="9a527af2a40c603d40f1de09f2578b599ccdf5ed"
MODEL_FILE="gemma-4-12B-it-QAT-Q4_0.gguf"
MODEL_SHA256="929fde4e951e520b74806268e8e8ffaa20a20fab955f3606d5ce7b2c35798501"
# as scripts/infer-residue.sh loads it: prompt v3 is ~3,000 tokens
CONTEXT=8192

waiting="$(uv run uisce-infer --count)"
if [ "$waiting" -eq 0 ]; then
  echo "nothing waits for the model"
  exit 0
fi
echo "$waiting notices wait for the model"

scratch="$(mktemp -d)"
server_pid=""
cleanup() {
  if [ -n "$server_pid" ]; then kill "$server_pid" 2>/dev/null || true; fi
  rm -rf "$scratch"
}
trap cleanup EXIT

# Sets `remaining` to the seconds left. Ends the run if there are none.
stop_if_out_of_time() {
  remaining=$((deadline - SECONDS))
  if [ "$remaining" -le 0 ]; then
    echo "ran out of time before $1"
    exit 0
  fi
}

download() {
  local url=$1 file=$2
  # curl reads --max-time 0 as no limit
  stop_if_out_of_time "a download"
  curl -fL --retry 3 --retry-max-time "$remaining" --connect-timeout 15 --max-time "$remaining" -sS -o "$file" "$url"
}

download "https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_TAG/llama-$LLAMA_TAG-bin-ubuntu-x64.tar.gz" \
  "$scratch/llama.tar.gz"
echo "$LLAMA_SHA256  $scratch/llama.tar.gz" | sha256sum -c -
mkdir "$scratch/llama"
tar -xzf "$scratch/llama.tar.gz" -C "$scratch/llama"
server="$(find "$scratch/llama" -name llama-server -type f | head -1)"

download "https://huggingface.co/$MODEL_REPO/resolve/$MODEL_REVISION/$MODEL_FILE" "$scratch/$MODEL_FILE"
echo "$MODEL_SHA256  $scratch/$MODEL_FILE" | sha256sum -c -

# one slot, so every notice reuses the prompt the first one left in the cache
"$server" -m "$scratch/$MODEL_FILE" -ngl 0 -t "$(nproc)" -c "$CONTEXT" -np 1 \
  --port 1234 --reasoning off --no-webui >"$scratch/llama.log" 2>&1 &
server_pid=$!
if ! timeout 180 bash -c 'until curl -fs -o /dev/null http://localhost:1234/health; do sleep 2; done'; then
  tail -20 "$scratch/llama.log" >&2
  exit 1
fi

lscpu | grep "Model name"
# Runners differ several times over in speed, so the run is cut by the clock, not
# by a count. Each answer is on disk as it is made; the cut loses the one in flight.
stop_if_out_of_time "reading the first notice"
status=0
# unbuffered: the cut would otherwise take the run's own output with it
PYTHONUNBUFFERED=1 timeout "$remaining" uv run uisce-infer || status=$?
if [ "$status" -eq 124 ]; then
  echo "out of time: the rest wait for the next build"
  exit 0
fi
exit "$status"

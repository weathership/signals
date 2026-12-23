#!/usr/bin/env bash
# Latch a finished DR review so the next session knows when it was done
# and which model did it.
#   scripts/dr_review_record.sh --model "Grok 4.7" --note docs/scratch/... --generation 1
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MODEL=""
NOTE=""
GENERATION=""
STATE="${DR_REVIEW_STATE:-$ROOT/build/dr-review/last-review.json}"

while [ $# -gt 0 ]; do
  case "$1" in
    --model) MODEL="${2:-}"; shift 2 ;;
    --note) NOTE="${2:-}"; shift 2 ;;
    --generation) GENERATION="${2:-}"; shift 2 ;;
    --state) STATE="${2:-}"; shift 2 ;;
    -h|--help)
      sed -n '2,6p' "$0" | sed 's/^# \?//'
      exit 0
      ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [ -z "$MODEL" ] || [ -z "$NOTE" ] || [ -z "$GENERATION" ]; then
  echo "ERROR: --model, --note, and --generation are required" >&2
  exit 2
fi
case "$GENERATION" in
  ''|*[!0-9]*) echo "ERROR: generation must be an integer" >&2; exit 2 ;;
esac

mkdir -p "$(dirname "$STATE")"
MODEL="$MODEL" NOTE="$NOTE" GENERATION="$GENERATION" STATE="$STATE" \
python3 - <<'PY'
import json
import os
from datetime import datetime, timezone

state = os.environ["STATE"]
doc = {
    "reviewed_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "model": os.environ["MODEL"],
    "note": os.environ["NOTE"],
    "framework_generation": int(os.environ["GENERATION"]),
}
tmp = state + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(doc, fh, indent=2)
    fh.write("\n")
os.replace(tmp, state)
print(doc["reviewed_utc"])
PY
